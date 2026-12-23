"""Idle-time upkeep of the people cards, room cards and her diary.

The writing itself is ``cards.compose``. This file decides when it may run and
keeps its cost visible: one long-form call outside the chat budget, metered in
the shared operations list and in the self-development ledger.
"""

import json
import re
import time
from contextlib import closing

from . import cards, localtime
from .model import ModelError

TASK = "整理印象"
DAILY_RUNS = 14
MAX_OUTPUT = 6000
TIMEOUT = 90.0
QUIET = 20  # seconds without a group message
PAUSES = {"failed": 1800, "unavailable": 1800, "stale": 300}
BAD_ANSWER = {"invalid_output", "incomplete", "output_limit"}
UNSENT = {"not_configured", "bad_config", "budget", "interrupted", "bad_endpoint",
          "remote_disabled", "bad_input", "input_too_large", "unsupported_model"}


def _object(text):
    """The JSON object of a long-form reply, with or without a code fence."""
    found = re.search(r"\{.*\}", text if isinstance(text, str) else "", re.S)
    if not found:
        raise ModelError("invalid_output")
    try:
        return json.loads(found.group(0))
    except (ValueError, RecursionError):
        raise ModelError("invalid_output") from None


def allowed(app):
    """Background notes follow the owner's switches and never compete with a chat turn."""
    return bool(app.controls["mate"] and app.controls["background"] and app.settings["auto"]
                and app.live and not app.halt.is_set() and not app.stop.is_set()
                and app.transport.connected and app._ws_idle()
                and time.monotonic() - app.live.last_received >= QUIET)


def runs_today(meter, now):
    count, = meter.execute("SELECT count(*) FROM ops WHERE ts>=? AND task=?",
                           (int(now) - int(now) % 86400, TASK)).fetchone()
    return count


class Worker:
    def __init__(self, app, pool, connect):
        self.app, self.pool, self.connect = app, pool, connect
        self.paused = {}
        self.turn = 0

    def _ask(self, now):
        def ask(system, payload):
            outcome, tokens, submitted = "ok", 0, False
            try:
                pool = self.pool(self.app)
                submitted = True
                text, tokens = pool.develop(
                    system, [{"role": "user", "content": payload}],
                    max_output_tokens=MAX_OUTPUT, timeout=TIMEOUT)
                return _object(text)
            except ModelError as error:
                outcome = error.code
                if outcome in BAD_ANSWER:
                    raise
                raise cards.Unavailable() from None
            except Exception:
                outcome = "failed"
                raise cards.Unavailable() from None
            finally:
                if submitted and outcome not in UNSENT:
                    spent = tokens or ((len(system) + len(payload)) // 2 if outcome in BAD_ANSWER else 0)
                    with self.app.meter_gate:
                        self.app.meter.execute(
                            "INSERT INTO ops VALUES(?,?,?,?,?,?,?)",
                            (int(now), self.app.session["lane"], TASK, outcome, spent, 0, spent))
                        self.app.meter.commit()
                    if spent and self.app.dev:
                        self.app.dev.ledger.charge(spent)
        return ask

    def step(self, now=None):
        """Update at most one room; returns its result, or None when nothing was due."""
        now = time.time() if now is None else now
        app = self.app
        if not allowed(app) or runs_today(app.meter, now) >= DAILY_RUNS:
            return None
        if app.dev and app.dev.ledger.remaining() <= 0:
            return None
        rooms = list(app.rooms)
        for offset in range(len(rooms)):
            index = (self.turn + offset) % len(rooms)
            room = rooms[index]
            if not app.live_allowed(room) or self.paused.get(room, 0) > now:
                continue
            with closing(self.connect(app.path)) as db:
                cards.init(db)
                zone = app.settings.get('timezone', localtime.DEFAULT)
                if not cards.pending(db, room, now, zone=zone):
                    continue
                self.turn = index + 1
                timeline = app.timeline
                result = cards.compose(db, room, now, self._ask(now), owner=app.july, zone=zone,
                                       enabled=lambda: (app.controls["mate"] and app.controls["background"]
                                                        and app.settings["auto"] and app.live_allowed(room)
                                                        and not app.halt.is_set() and not app.stop.is_set()),
                                       withdrawn=lambda mid: timeline.withdrawn(room, None, mid))
            self.paused[room] = now + PAUSES.get(result["status"], 60)
            return result
        return None

    def run(self):
        while not self.app.halt.wait(30):
            try:
                self.step()
            except Exception:
                # Notes are optional: a bad pass must never reach the chat side.
                self.app.halt.wait(300)
