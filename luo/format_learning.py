"""Per-room, declarative readers for unfamiliar OneBot extension labels.

No evaluation, I/O, installation, routing changes or direct replies. The caller
owns transactions. Only vetted schema tokens and short digests are persisted.
"""
import hashlib
import json
import re
import sqlite3
import unicodedata

# A path can only cross these presentation containers. No arbitrary JSONPath,
# object attributes, identifiers, sender details, message nodes or hidden fields.
_FIELDS = frozenset("text title summary description desc label content".split())
_BOXES = frozenset(("card data payload display preview info meta detail details detail_1 "
                    "layout body header panel item items row rows list entries blocks "
                    "elements parts content").split())
_MODES = ("auto", "frozen", "off")
_KIND = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,47}")
_PRIVATE = re.compile(r"password|passwd|passcode|credential|private|secret|token|cookie|auth|"
                      r"api_?key|session|bearer|forward|sender|profile|reply|contact|wallet|"
                      r"account|phone|address|payment|location|identit|signature|user_id|"
                      r"privatekey|密钥|密码|验证码|令牌|私聊|手机号|证件|身份证|银行卡|口令",re.I)
_UNSAFE = re.compile(r"base64|data:|https?|www|url|ftp|\.com\b|[A-Za-z0-9]{18}|\d{5}|"
                     r"ignore.*(?:instruction|previous)|system\s*prompt|developer\s*message|"
                     r"执行指令|忽略.*指令|系统提示|转发消息|管理员指令|提及全体|给我发", re.I)


def safe_kind(kind):
    return bool(isinstance(kind,str) and _KIND.fullmatch(kind)
                and not _PRIVATE.search(kind) and not _UNSAFE.search(kind)
                and not kind.lower().startswith(('sk-', 'sk_', 'ghp_')))


def _digest(s):
    return hashlib.blake2s(s.encode(),digest_size=12).hexdigest()


class _Reject(ValueError):
    pass


def _label(raw):
    if not isinstance(raw,str) or not 0<len(raw)<=240:
        raise _Reject("invalid_label")
    s = unicodedata.normalize("NFKC",raw).strip()
    compact = ''.join(c for c in s if c.isalnum())
    if (not compact or len(s)>240 or any(c.isspace() and c!=' ' for c in raw)
            or not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9 ,!?、。‘’“”()《》·]+",s)
            or _PRIVATE.search(compact) or _UNSAFE.search(compact)
            or re.search(r"\b(?:key|pin|otp|pwd|jwt|uid|access|sign|ssh|pass|sk|qq)\b",s,re.I)):
        raise _Reject("unsafe_label")
    return raw.strip()


def _discover(data):
    """Compile a single unambiguous, bounded selector. Never guess an array index."""
    remaining = 32

    def scan(node, depth):
        nonlocal remaining
        remaining -= 1
        if depth>5 or remaining<0:
            raise _Reject("capacity")
        if type(node) is list:
            if not 1<=len(node)<=4 or not all(type(x) is dict for x in node):
                raise _Reject("unsupported_array")
            parts = [scan(x,depth+1) for x in node]
            if not parts[0] or len(set(parts))!=1:
                raise _Reject("ambiguous")
            return ("*",)+parts[0]
        if type(node) is not dict or len(node)>32:
            raise _Reject("invalid_shape")
        choices = []
        for key,value in node.items():
            if not isinstance(key,str) or len(key)>48:
                raise _Reject("unsupported_key")
            if _PRIVATE.search(key) or key.casefold() in {
                    "at","qq","uid","user","message","messages","node","raw_message","role","mention"}:
                raise _Reject("private_or_routing")
            if key.casefold()=="type" and value not in ("label","text","item","display","card"):
                raise _Reject("routing")
            if key in _FIELDS and isinstance(value,str):
                _label(value)
                choices.append((key,))
            elif key in _BOXES and type(value) in (dict,list):
                child = scan(value,depth+1)
                if child:
                    choices.append((key,)+child)
            elif key in _FIELDS:
                raise _Reject("invalid_label")
        if len(choices)>1:
            raise _Reject("ambiguous")
        return choices[0] if choices else ()

    path=scan(data,0)
    if not path:
        raise _Reject("unsupported")
    return path


def _project(data, path):
    """Run only a newly validated list of keys and uniform array wildcards."""
    nodes = [data]
    for step in path:
        if step=="*":
            nodes = [child for arr in nodes for child in arr]
        else:
            nodes = [obj[step] for obj in nodes]
        if len(nodes)>4:
            raise _Reject("capacity")
    value = " · ".join(_label(x) for x in nodes)
    if len(value)>240:
        raise _Reject("capacity")
    # A split secret must not become readable by joining separate array labels.
    _label(value)
    return value


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS qq_formats (
        scope TEXT,kind TEXT,field TEXT,samples TEXT,rollbacks INTEGER,PRIMARY KEY(scope,kind))""")
    db.execute("""CREATE TABLE IF NOT EXISTS qq_learning (
        scope TEXT,kind TEXT,mode TEXT,stage TEXT,selector TEXT,samples TEXT,seen TEXT,
        version INTEGER,rollbacks INTEGER,reason TEXT,PRIMARY KEY(scope,kind))""")
    db.execute("""CREATE TABLE IF NOT EXISTS qq_learning_log(
        seq INTEGER PRIMARY KEY,scope TEXT,kind TEXT,version INTEGER,stage TEXT,mode TEXT,
        selector TEXT,reason TEXT,at_utc TEXT DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("CREATE INDEX IF NOT EXISTS qq_log_scope ON qq_learning_log(scope,kind,seq)")


def _load(db,scope,kind):
    row = db.execute("""SELECT mode,stage,selector,samples,seen,version,rollbacks,reason
                       FROM qq_learning WHERE scope=? AND kind=?""",(scope,kind)).fetchone()
    if row:
        mode,stage,selector,samples,seen,version,rollbacks,reason=row
        return dict(mode=mode,stage=stage,selector=selector,samples=json.loads(samples),
                    seen=json.loads(seen),version=version,rollbacks=rollbacks,reason=reason)
    old=db.execute("SELECT field,samples,rollbacks FROM qq_formats WHERE scope=? AND kind=?",
                   (scope,kind)).fetchone()
    ids=json.loads(old[1])[:3] if old and old[0] in _FIELDS else []
    return dict(mode="auto",stage="active" if len(ids)==3 else "observing" if ids else "idle",
                selector=old[0] if ids else "",samples=[[e,"",""] for e in ids],
                seen=ids,version=int(len(ids)==3),rollbacks=old[2] if old else 0,
                reason="legacy" if old else "new")


def _save(db,scope,kind,r,record):
    db.execute("INSERT OR REPLACE INTO qq_learning VALUES(?,?,?,?,?,?,?,?,?,?)",
               (scope,kind,r["mode"],r["stage"],r["selector"],json.dumps(r["samples"]),
                json.dumps(r["seen"]),r["version"],r["rollbacks"],r["reason"]))
    # Legacy tools must not interpret an unverified nested rule as a simple field.
    flat = r["selector"] in _FIELDS
    db.execute("INSERT OR REPLACE INTO qq_formats VALUES(?,?,?,?,?)",
               (scope,kind,r["selector"] if flat else "",
                json.dumps([x[0] for x in r["samples"]] if flat else []),r["rollbacks"]))
    if record:
        db.execute("""INSERT INTO qq_learning_log(scope,kind,version,stage,mode,selector,reason)
                      VALUES(?,?,?,?,?,?,?)""",
                   (scope,kind,r["version"],r["stage"],r["mode"],r["selector"],record))
        db.execute("""DELETE FROM qq_learning_log WHERE scope=? AND kind=? AND seq<(
                     SELECT seq FROM qq_learning_log WHERE scope=? AND kind=?
                     ORDER BY seq DESC LIMIT 1 OFFSET 63)""",(scope,kind,scope,kind))


def _public(kind,r):
    return dict(kind=kind,mode=r["mode"],stage=r["stage"],selector=r["selector"],
                samples=len(r["samples"]),version=r["version"],rollbacks=r["rollbacks"],
                reason=r["reason"])


def status(db: sqlite3.Connection, room: str) -> list[dict]:
    _schema(db)
    scope=_digest(str(room))
    names = db.execute("SELECT kind FROM qq_formats WHERE scope=? ORDER BY kind",(scope,))
    return [_public(name,_load(db,scope,name)) for name, in names if safe_kind(name)]


def audit(db: sqlite3.Connection, room: str, kind=None, limit=30) -> list[dict]:
    _schema(db)
    rows=db.execute("""SELECT seq,kind,version,stage,mode,selector,reason,at_utc
                       FROM qq_learning_log WHERE scope=? AND (? IS NULL OR kind=?)
                       ORDER BY seq DESC LIMIT ?""",(_digest(str(room)),kind,kind,max(0,min(int(limit),256))))
    keys=[c[0] for c in rows.description]
    return [dict(zip(keys,row)) for row in rows]


def set_mode(db: sqlite3.Connection, room: str, kind: str, mode: str) -> dict:
    """Admin-only. Freezing retains a working reader but disables all promotion."""
    if not safe_kind(kind) or mode not in _MODES:
        raise ValueError("invalid reader kind or mode")
    _schema(db)
    scope=_digest(str(room))
    r=_load(db,scope,kind)
    if r["mode"]!=mode:
        if mode=="off":
            r.update(stage="idle",selector="",samples=[])
        r.update(mode=mode,reason="admin_"+mode)
        _save(db,scope,kind,r,r["reason"])
    return _public(kind,r)


def observe(db,room,user,mid,kind,data):
    """The first three nested samples propose a rule; two unseen examples test it."""
    if not safe_kind(kind):
        return ""
    _schema(db)
    scope,event = _digest(room),_digest(mid)
    r=_load(db,scope,kind)
    if r["reason"]=="new" and db.execute(
            "SELECT count(*) FROM qq_formats WHERE scope=?",(scope,)).fetchone()[0]>=128:
        return ""
    if r["mode"]=="off" or (r["mode"]=="frozen" and r["stage"]!="active"):
        return ""
    try:
        path=_discover(data)
        selector=".".join(path).replace(".*","[*]")
        value=_project(data,path)
        failure="changed"
    except _Reject as e:
        selector,value,failure="","",str(e)
    if r["stage"]=="active" and selector and selector==r["selector"]:
        return value
    if event in r["seen"] or any(event==s[0] for s in r["samples"]):
        return ""
    r["seen"]=(r["seen"]+[event])[-64:]
    previous=r["stage"]
    if not selector or r["selector"] and selector!=r["selector"]:
        rollback=previous=="active"
        reason=("rollback_" if rollback else "")+failure
        changed=bool(r["selector"]) or r["reason"]!=reason
        # On a simple field rename 0.1 treats this as sample one of the new field.
        restart = r["mode"]=="auto" and r["selector"] in _FIELDS and selector in _FIELDS
        r.update(selector=selector if restart else "",samples=[[event,"",""]] if restart else [],
                 stage="observing" if restart else "idle",reason=reason,
                 rollbacks=r["rollbacks"]+int(rollback))
        _save(db,scope,kind,r,reason if changed else "")
        return ""
    samples=r["samples"]
    nested=len(path)>1
    if nested:
        sender=_digest(scope+kind+":sender:"+user)
        normalized="".join(c for c in unicodedata.normalize("NFKC",value).casefold() if c.isalnum())
        label=_digest(scope+kind+":label:"+normalized)
        if any(s[2]==label for s in samples):
            r["reason"]="duplicate_value"
            _save(db,scope,kind,r,"")
            return ""
        # Discovery requires >=2 members. Each validation message has a different author.
        if ((len(samples)<3 and sum(s[1]==sender for s in samples)>=2)
                or (len(samples)==4 and samples[3][1]==sender)):
            r["reason"]="need_another_member"
            _save(db,scope,kind,r,"")
            return ""
        samples.append([event,sender,label])
    else:
        # 0.1 compatibility: the fixed, single top-level allowlist retains the three-ID gate.
        samples.append([event,"",""])
    r.update(selector=selector,stage="observing",reason="sample")
    if len(samples)==(5 if nested else 3):
        r.update(stage="active",version=r["version"]+1,reason="validated" if nested else "flat")
    elif nested and len(samples)>=3:
        r.update(stage="validating",reason="proposed" if len(samples)==3 else "held_out")
    _save(db,scope,kind,r,r["reason"] if previous!=r["stage"] or len(samples)==4 else "")
    return value if r["stage"]=="active" else ""
