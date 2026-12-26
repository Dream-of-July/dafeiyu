"""Daily usage and budget for self-development, separate from the chat meter.

One small JSON file on the host side (never inside the sandboxed workspace):
``{"days": {"2026-12-19": {"tokens": 1234, "calls": 7}}}``.  The day boundary
is UTC, like the chat meter in luo/model.py.  Standard library only.
"""

from __future__ import annotations

import json
import math
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from platforms import native
from platforms.base import atomic_write as atomic_private

DEFAULT_DAILY_TOKENS = 2_000_000
KEPT_DAYS = 30


def utc_day(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).date().isoformat()


def next_utc_midnight(now: float) -> int:
    return (int(now) // 86400 + 1) * 86400


def atomic_write(path: Path, data: bytes) -> None:
    """Write through a private temporary file in the same directory."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_private(native, path, data)


def read_json(path: Path, default):
    try:
        if Path(path).is_symlink():
            return default
        with open(path, "rb") as handle:
            value = json.loads(handle.read())
    except (OSError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


class DevLedger:
    """``remaining()``, ``charge(tokens)``, ``usage()``; safe across threads."""

    def __init__(self, path: Path, *, daily_tokens: int = DEFAULT_DAILY_TOKENS, clock=None):
        self.path = Path(path)
        self.daily_tokens = max(0, int(daily_tokens))
        self._clock = clock or time.time
        self._lock = threading.Lock()

    def _load(self):
        data = read_json(self.path, {})
        days = data.get("days")
        if not isinstance(days, dict):
            days = data["days"] = {}
        day = utc_day(self._clock())
        row = days.get(day)
        if not isinstance(row, dict):
            row = days[day] = {}
        for key in ("tokens", "calls", "bonus", "extra"):
            if type(row.get(key)) is not int or row[key] < 0:
                row[key] = 0
        for key in ("auto", "talk"):
            old = row["tokens"] if key == "auto" else 0
            if not isinstance(row.get(key), dict):
                row[key] = dict(tokens=old, unpriced=old, usd=0.0)
            bucket = row[key]
            # Existing mixed days have no way to identify the subscription portion.
            if row.get("subscription") and not row.get("paid"):
                bucket["subscription_usd"] = bucket["usd"]
            else:
                bucket.setdefault("subscription_usd", 0.0)
        return data, day, row

    def _save(self, data):
        for old in sorted(data["days"])[:-KEPT_DAYS]:
            del data["days"][old]
        atomic_write(self.path, json.dumps(data, sort_keys=True).encode())

    def _spend(self, data, day, row):
        count = 1 + row["extra"]
        dollars = round(data.get("cap_usd", 2.0) * count, 2)
        tokens = self.daily_tokens * count + row["bonus"]
        auto = row["auto"]
        left = min(1 - auto["usd"] / dollars if dollars else 0,
                   1 - auto["unpriced"] / tokens if tokens else 0)
        def amounts(bucket):
            return dict(bucket, paid_usd=round(bucket["usd"] - bucket["subscription_usd"], 12))
        return dict(day=day, talk=amounts(row["talk"]), subscription=bool(row.get("subscription")) and not row.get("paid"), cap=data.get("cap_usd", 2.0),
                    auto=dict(amounts(auto), cap_usd=dollars, cap_tokens=tokens, left=max(0, left)))

    def spend(self):
        with self._lock:
            return self._spend(*self._load())

    def usage(self) -> dict:
        with self._lock:
            data, day, row = self._load()
            auto = self._spend(data, day, row)["auto"]
            return dict(day=day, used=row["tokens"], calls=row["calls"], limit=auto["cap_tokens"],
                        bonus=row["bonus"], remaining=self._remaining(auto))

    def set_bonus(self, tokens: int) -> dict:
        with self._lock:
            data, _, row = self._load()
            row["bonus"] = max(0, int(tokens))
            self._save(data)
        return self.usage()

    def set_cap(self, usd):
        with self._lock:
            data, _, _ = self._load()
            data["cap_usd"] = usd
            self._save(data)

    def more(self):
        with self._lock:
            data, _, row = self._load()
            row["extra"] += 1
            self._save(data)

    @staticmethod
    def _remaining(auto):
        return auto["cap_tokens"] - auto["unpriced"] if auto["left"] > 0 else 0

    def remaining(self) -> int:
        return self._remaining(self.spend()["auto"])

    def charge(self, tokens: int, *, talk=False, reply=None) -> int:
        """Old calls without pricing count towards the unpriced token allowance."""
        tokens = max(0, int(tokens or 0))
        usd = getattr(reply, "usd", None)
        with self._lock:
            data, day, row = self._load()
            row["tokens"] += tokens
            row["calls"] += 1
            bucket = row["talk" if talk else "auto"]
            bucket["tokens"] += tokens
            if isinstance(usd, (float, int)) and math.isfinite(usd) and usd >= 0:
                bucket["usd"] = round(bucket["usd"] + usd, 12)
                if getattr(reply, "subscription", False):
                    bucket["subscription_usd"] = round(bucket["subscription_usd"] + usd, 12)
            else:
                bucket["unpriced"] += tokens
            if getattr(reply, "subscription", False):
                row["subscription"] = True
            elif usd:
                row["paid"] = True
            self._save(data)
            return self._remaining(self._spend(data, day, row)["auto"])
