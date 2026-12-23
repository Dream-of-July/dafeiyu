"""Trusted public material in, read-only local matching out. Caller owns transactions."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import re
import socket
import sqlite3
import ssl
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

_DAY = 86_400
_MAX_FEED_BYTES = 512 * 1024


def _init(db):
    # executescript would silently commit the caller's transaction.
    for sql in (
        """CREATE TABLE IF NOT EXISTS public_versions (
               event TEXT, revision INTEGER, title TEXT, summary TEXT, url TEXT, source TEXT,
               published INTEGER, tags TEXT, fingerprint TEXT, opinion TEXT, opinion_at INTEGER,
               PRIMARY KEY(event,revision))""",
        "CREATE TABLE IF NOT EXISTS public_head (event TEXT PRIMARY KEY, revision INTEGER)",
        """CREATE TABLE IF NOT EXISTS public_terms (
               term TEXT, event TEXT, weight INTEGER, PRIMARY KEY(term,event)) WITHOUT ROWID""",
        "CREATE INDEX IF NOT EXISTS public_terms_by_event ON public_terms(event)",
        """CREATE TABLE IF NOT EXISTS event_interest (
               room TEXT, event TEXT, revision INTEGER, seen INTEGER, score REAL,
               PRIMARY KEY(room,event))""",
        """CREATE TABLE IF NOT EXISTS event_shared (
               room TEXT, event TEXT, revision INTEGER, fingerprint TEXT, sent INTEGER,
               PRIMARY KEY(room,event,revision))""",
        "CREATE INDEX IF NOT EXISTS event_last_share ON event_shared(room,sent)",
    ):
        db.execute(sql)


def _norm(value):
    return unicodedata.normalize("NFKC", value).casefold()


_STOP = set("一个 这次 这个 还有 怎么 什么 为啥 你们 有人 知道 觉得 就是 那个 我们 不是 可以 到底 是不 已经 进行 发布 最新 消息 the and of in to is a".split())


def topic_terms(text):
    result = set()
    for piece in re.findall(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9+_.-]*", _norm(text)):
        if piece[0] >= "\u3400":
            result.update(piece[i:i+2] for i in range(len(piece)-1))
        elif len(piece) >= 2:
            result.add(piece.rstrip("."))
    return result - _STOP


def _url(url):
    if (not isinstance(url, str) or len(url) > 800 or "\\" in url or "[cq:" in url.lower()
            or re.search(r"[\s\x00-\x1f\x7f]", url)):
        raise ValueError("Invalid public URL")
    u = urlsplit(url)
    host = u.hostname or ""
    if (u.scheme != "https" or u.username is not None or u.port not in (443, None)
            or not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z][a-z0-9-]{1,62}", host)
            or host.endswith((".localhost", ".local", ".internal"))):
        raise ValueError("Expected public HTTPS name on port 443")
    return u


def _url_id(u):
    canonical = u._replace(netloc=u.hostname, fragment="").geturl()
    return hashlib.sha256(canonical.encode()).hexdigest()[:24]


_LINKS = re.compile(r"""https://[^\s<>"'，。！？；、）】》]+""", re.I)


def _field(s, n):
    if not isinstance(s, str) or not s.strip() or "\0" in s:
        raise ValueError("Invalid public text")
    return " ".join(s.split())[:n]


def _item(raw, now):
    url = _url(raw["url"])
    key = raw.get("key") or _url_id(url)
    if not isinstance(key, str) or not re.fullmatch(r"[\w.:-]{1,100}", key):
        raise ValueError("Invalid event key")
    ts = raw.get("published", now)
    tags = raw.get("tags", [])
    if type(ts) is not int or not 0 <= ts <= now or not isinstance(tags, list):
        raise ValueError("Invalid publication time or tags")
    tags = list(dict.fromkeys(_field(tag, 24) for tag in tags[:10]))
    title = _field(raw["title"], 112)
    summary = _field(raw.get("summary") or title, 320)
    source = _field(raw.get("source") or url.hostname, 64)
    sig = hashlib.sha256(_norm(title + "\n" + summary).encode()).hexdigest()
    return key, title, summary, raw["url"], source, ts, tags, sig


def ingest(db: sqlite3.Connection, items: list[dict], now: int) -> int:
    """Administrator import only. Never pass incoming chat or model output here."""
    _init(db)
    changed = 0
    for key, title, body, url, source, ts, tags, sig in [_item(raw, now) for raw in items]:
        last = db.execute(
            "SELECT revision,published,fingerprint FROM public_versions "
            "WHERE event=? ORDER BY revision DESC LIMIT 1", (key,)).fetchone()
        if last and (last[1] > ts or last[2] == sig):
            continue
        # Some feeds repeat multiple edits with the same publication timestamp.
        if last and last[1] == ts and db.execute(
            "SELECT 1 FROM public_versions WHERE event=? AND published=? AND fingerprint=?",
            (key, ts, sig)).fetchone():
            continue
        rev = last[0] + 1 if last else 1
        db.execute("INSERT INTO public_versions VALUES(?,?,?,?,?,?,?,?,?,NULL,NULL)",
                   (key, rev, title, body, url, source, ts, json.dumps(tags, ensure_ascii=False), sig))
        db.execute("INSERT OR REPLACE INTO public_head VALUES(?,?)", (key, rev))
        terms = dict.fromkeys(topic_terms(body), 1)
        terms.update(dict.fromkeys(topic_terms(title), 3))
        for tag in tags:
            terms.update(dict.fromkeys(topic_terms(tag), 4))
            terms["#" + _norm(tag)] = 0  # exact matches for proactive discovery only
        terms["@" + key] = 0
        # Earlier public links still identify this event after a correction.
        db.execute("DELETE FROM public_terms WHERE event=? AND term NOT LIKE '=%'", (key,))
        db.execute("INSERT OR IGNORE INTO public_terms VALUES(?,?,10000)", ("=" + _url_id(_url(url)), key))
        db.executemany("INSERT INTO public_terms VALUES(?,?,?)",
                       ((word, key, weight) for word, weight in terms.items()))
        changed += 1
    # Every group message searches the terms, and nothing is picked from more than three days back.
    # Keep versions and heads: they stop a feed that still lists an old item from indexing it again.
    db.executemany("DELETE FROM public_terms WHERE event=?", db.execute(
        """SELECT h.event FROM public_head h JOIN public_versions v USING(event,revision) WHERE v.published<?
           AND EXISTS (SELECT 1 FROM public_terms t WHERE t.event=h.event)
           AND h.event NOT IN (SELECT event FROM event_interest) LIMIT 100""", (now-14*_DAY,)).fetchall())
    return changed


def _read(db, key, now):
    rows = db.execute("SELECT revision,title,summary,url,source,published,tags,opinion,opinion_at "
                      "FROM public_versions WHERE event=? ORDER BY revision DESC LIMIT 2", (key,)).fetchall()
    if not rows:
        return None
    fields = "revision title summary url source published tags opinion opinion_at".split()
    event = dict(zip(fields, rows[0]))
    event["tags"] = json.loads(event["tags"])
    previous = None
    if len(rows) == 2:
        previous = dict(zip(fields, rows[1]))
        previous.pop("tags")
        previous["summary"] = previous["summary"][:120]
    return dict(event, key=key, previous=previous, age_seconds=max(0, now-event["published"]))


def lookup(db, text: str, now: int) -> list[dict]:
    """No network queries. The terms of private messages never enter the public index."""
    _init(db)
    text = text[-2048:]
    words = sorted(topic_terms(_LINKS.sub(" ", text)))[:256]
    # Never request a URL pasted by a member. Match known links locally by digest.
    for url in _LINKS.findall(text)[:8]:
        try:
            words.append("=" + _url_id(_url(url.rstrip(".,!?;)"))))
        except ValueError:
            continue
    if not words:
        return []
    matches = db.execute(f"""
        SELECT t.event FROM public_terms t JOIN public_head h USING(event)
        JOIN public_versions v USING(event,revision)
        WHERE t.term IN ({','.join('?' for _ in words)}) AND v.published<=?
        GROUP BY t.event HAVING SUM(t.weight)>=3
        ORDER BY SUM(t.weight) DESC, v.published DESC, t.event LIMIT 3
    """, (*words, now))
    return [_read(db, key, now) for key, in matches]


def generate_public_opinion(db, key: str, now: int, generate) -> str | None:
    """generate(public_context: dict) -> str|None. Use a fresh stateless model session."""
    _init(db)
    event = _read(db, key, now)
    if not event or event["published"] > now:
        return None
    if event["opinion"] is not None:
        return event["opinion"]
    event["opinion_history"] = [
        dict(revision=r, opinion=opinion, opinion_at=at)
        for r, opinion, at in db.execute(
            "SELECT revision,opinion,opinion_at FROM public_versions WHERE event=? "
            "AND opinion IS NOT NULL ORDER BY revision DESC LIMIT 3", (key,))
    ]
    revision = event["revision"]
    draft = generate(event)
    if draft is None or not isinstance(draft, str) or not 0 < len(draft.strip()) <= 240:
        return None
    db.execute("""UPDATE public_versions SET opinion=?,opinion_at=?
                  WHERE event=? AND revision=? AND opinion IS NULL
                  AND revision=(SELECT revision FROM public_head WHERE event=?)""",
               (_field(draft, 240), now, key, revision, key))
    current = _read(db, key, now)
    return current["opinion"] if current["revision"] == revision else None


def observe(db, room: str, text: str, now: int) -> list[dict]:
    """Record only the strongest match locally; return candidates for the current turn."""
    matches = lookup(db, text, now)
    for item in matches[:1]:
        db.execute("""INSERT INTO event_interest VALUES(?,?,?,?,1)
                      ON CONFLICT(room,event) DO UPDATE SET revision=excluded.revision,
                      seen=excluded.seen,score=CASE WHEN excluded.seen-seen>2592000 THEN 1
                      WHEN excluded.seen-seen>=300 THEN min(5,score+1) ELSE score END
                      WHERE excluded.seen>=seen""", (room, item["key"], item["revision"], now))
    db.execute("DELETE FROM event_interest WHERE room=? AND seen<?", (room, now-30*_DAY))
    return matches


def suggest(db, room: str, now: int) -> dict | None:
    """A suggestion isn't a send. Require fresh public content and demonstrated interest."""
    _init(db)
    if db.execute("SELECT 1 FROM event_shared WHERE room=? AND sent>? LIMIT 1",
                  (room, now-_DAY//2)).fetchone():
        return None
    preferences = {}
    for key, score, seen, tags in db.execute("""
        SELECT event, i.score, i.seen, v.tags FROM event_interest i
        JOIN public_versions v USING(event,revision)
        WHERE room=? AND seen BETWEEN ? AND ? ORDER BY seen DESC,event LIMIT 32
    """, (room, now-30*_DAY, now)):
        weight = score * 0.5 ** ((now-seen)/(7*_DAY))
        preferences["@" + key] = 2 * weight
        for tag in json.loads(tags):
            term = "#" + _norm(tag)
            preferences[term] = max(preferences.get(term, 0), weight)
    if not preferences:
        return None
    candidates = db.execute(f"""
        SELECT event, t.term, v.published FROM public_terms t JOIN public_head h USING(event)
        JOIN public_versions v USING(event,revision)
        WHERE t.term IN ({','.join('?' for _ in preferences)}) AND v.published BETWEEN ? AND ?
        AND NOT EXISTS (SELECT 1 FROM event_interest i WHERE i.room=?
                        AND i.event=t.event AND i.revision=v.revision)
        AND NOT EXISTS (SELECT 1 FROM event_shared s WHERE s.room=? AND s.fingerprint=v.fingerprint)
    """, (*preferences, now-3*_DAY, now, room, room))
    winner = max(((preferences[t] * 0.5 ** ((now-ts)/_DAY), ts, key)
                  for key, t, ts in candidates), default=None)
    return _read(db, winner[2], now) if winner else None


def mark_shared(db, room: str, key: str, now: int, *, revision: int | None = None):
    """Call only on confirmed delivery. Pass the suggested revision if sending asynchronously."""
    _init(db)
    db.execute("""INSERT OR IGNORE INTO event_shared
                  SELECT ?,event,revision,fingerprint,? FROM public_versions WHERE event=?
                  AND revision=COALESCE(?,(SELECT revision FROM public_head WHERE event=?))""",
               (room, now, key, revision, key))


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _plain(node):
    parser = _Text()
    parser.feed(" ".join(node.itertext())[:4096])
    parser.close()
    return " ".join(" ".join(parser.parts).split())


def _parse_feed(xml: bytes, url: str, now: int, tags=()):
    if len(xml) > _MAX_FEED_BYTES or b"\0" in xml or re.search(br"<!DOCTYPE|<!ENTITY", xml, re.I):
        raise ValueError("Invalid or oversized XML")
    root = ET.fromstring(xml.decode("utf-8-sig"))
    items = []
    for entry in (root.findall("./channel/item") + root.findall("./{*}entry"))[:64]:
        fields = {node.tag.split("}")[-1]: node for node in entry}
        try:
            link = fields["link"]
            href = urljoin(url, link.get("href") or (link.text or "").strip())
            _url(href)
            title = _plain(fields["title"])
            desc = next((fields[k] for k in ("description", "summary", "content") if k in fields), None)
            date = next((fields[k].text for k in ("updated", "pubDate", "published") if k in fields), None)
            if not date or not title or not (link.get("href") or (link.text or "").strip()):
                continue
            dt = parsedate_to_datetime(date) if "pubDate" in fields else datetime.fromisoformat(date)
            ts = int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())
            if not 0 <= ts <= now:
                continue
            categories = [c.get("term") or _plain(c) for c in entry.findall("{*}category")]
            items.append(dict(title=title, summary=_plain(desc) if desc is not None else title,
                              url=href, source=urlsplit(url).hostname, published=ts,
                              tags=list(tags) + [c for c in categories if c.strip()]))
        except (KeyError, ValueError, OverflowError, TypeError):
            continue
    return sorted(items, key=lambda item: item["published"])


def fetch_feed(url: str, now: int, *, tags=()) -> list[dict]:
    """Admin-configured endpoint only. Pin a validated address and verify TLS for the real host."""
    parsed = _url(url)
    from platforms import native

    broker = getattr(native, 'network_broker', lambda: None)()
    if broker is not None:
        status, _, xml = broker.fetch('feed', url, 6)
        if status != 200:
            raise ValueError("Unsupported feed response")
        return _parse_feed(xml, url, now, tags)
    host = parsed.hostname
    addrs = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(addr[-1][0]) for addr in addrs]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
        raise ValueError("Non-public feed endpoint")
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    conn = http.client.HTTPSConnection(host, timeout=6)
    try:
        with socket.create_connection((str(ips[0]), 443), timeout=6) as sock:
            conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            conn.request("GET", target, headers={"Accept-Encoding": "identity"})
            with conn.getresponse() as response:
                if response.status != 200 or response.getheader("Content-Encoding", "identity") != "identity":
                    raise ValueError("Unsupported feed response")
                xml = response.read(_MAX_FEED_BYTES + 1)
    finally:
        conn.close()
    return _parse_feed(xml, url, now, tags)
