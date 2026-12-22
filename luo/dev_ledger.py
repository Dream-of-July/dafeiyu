"""Daily token budget for self-development, separate from the chat meter.

One small JSON file on the host side (never inside the sandboxed workspace):
``{"days": {"2026-12-19": {"tokens": 1234, "calls": 7}}}``.  The day boundary
is UTC, like the chat meter in luo/model.py.  Standard library only.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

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
    temp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(6)}")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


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

    def _days(self) -> dict:
        days = read_json(self.path, {}).get("days")
        return days if isinstance(days, dict) else {}

    def _today(self, days: dict) -> tuple[str, dict]:
        day = utc_day(self._clock())
        entry = days.get(day)
        if not isinstance(entry, dict):
            entry = {}
        tokens = entry.get("tokens")
        calls = entry.get("calls")
        bonus = entry.get("bonus")
        return day, {
            "tokens": tokens if isinstance(tokens, int) and tokens >= 0 else 0,
            "calls": calls if isinstance(calls, int) and calls >= 0 else 0,
            "bonus": bonus if isinstance(bonus, int) and bonus >= 0 else 0,
        }

    def usage(self) -> dict:
        with self._lock:
            day, entry = self._today(self._days())
        limit = self.daily_tokens + entry["bonus"]
        return {
            "day": day,
            "used": entry["tokens"],
            "calls": entry["calls"],
            "limit": limit,
            "bonus": entry["bonus"],
            "remaining": max(0, limit - entry["tokens"]),
        }

    def set_bonus(self, tokens: int) -> dict:
        """The owner's one-off extra allowance for today (UTC); 0 removes it."""
        tokens = max(0, int(tokens))
        with self._lock:
            days = self._days()
            day, entry = self._today(days)
            entry["bonus"] = tokens
            days[day] = entry
            atomic_write(self.path, json.dumps({"days": days}, sort_keys=True).encode("utf-8"))
        return self.usage()

    def remaining(self) -> int:
        return self.usage()["remaining"]

    def charge(self, tokens: int) -> int:
        """Record one model call; returns what is left today (never negative)."""
        tokens = max(0, int(tokens or 0))
        with self._lock:
            days = self._days()
            day, entry = self._today(days)
            entry["tokens"] += tokens
            entry["calls"] += 1
            days[day] = entry
            for old in sorted(days)[:-KEPT_DAYS]:
                del days[old]
            atomic_write(self.path, json.dumps({"days": days}, sort_keys=True).encode("utf-8"))
            return max(0, self.daily_tokens + entry["bonus"] - entry["tokens"])
