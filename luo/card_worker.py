"""Idle-time upkeep of the people cards, room cards and her diary.

The writing itself is ``cards.compose``. This file decides when it may run and
keeps its cost visible: one long-form call outside the chat budget, metered in
the shared operations list and in the self-development ledger.
"""

import json
import re
import time
from contextlib import closing

from . import character
from . import cards, localtime, self_voice, voice
from .model import ModelError, record_op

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

    def _ask(self, now, task=TASK):
        def ask(system, payload):
            outcome, tokens, submitted, reply = "ok", 0, False, None
            try:
                pool = self.pool(self.app)
                submitted = True
                reply = pool.develop(
                    system, [{"role": "user", "content": payload}],
                    max_output_tokens=MAX_OUTPUT, timeout=TIMEOUT)
                text, tokens = reply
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
                    record_op(self.app.meter, int(now), self.app.session["lane"], task, outcome,
                              spent, 0, spent, getattr(reply, 'cached', 0))
                    self.app.meter.commit()
                    if spent and self.app.dev:
                        self.app.dev.ledger.charge(spent, reply=reply)
        return ask

    @character.pinned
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
                                       visits=app.inbox.visits if app.controls.get("visit") and app.inbox else None,
                                       enabled=lambda: (app.controls["mate"] and app.controls["background"]
                                                        and app.settings["auto"] and app.live_allowed(room)
                                                        and not app.halt.is_set() and not app.stop.is_set()),
                                       withdrawn=lambda mid: timeline.withdrawn(room, None, mid))
            self.paused[room] = now + PAUSES.get(result["status"], 60)
            return result
        return self._voice(now)

    @character.pinned
    def _voice(self, now):
        """Once a day, let her renew the examples she talks by."""
        app = self.app
        persona = voice.visible_persona(character.settings(app).get("persona") or voice.CHARACTER)
        zone = app.settings.get("timezone", localtime.DEFAULT)
        if self.paused.get((self_voice.TASK, character.id), 0) > now or not self_voice.due(app, persona, now, zone):
            return None
        self.paused[self_voice.TASK, character.id] = now + 6 * 3600  # whatever happens, no second try before that

        def enabled():
            return (app.controls["mate"] and app.controls["background"] and app.settings["auto"]
                    and persona == voice.visible_persona(app.settings.get("persona") or voice.CHARACTER)
                    and not app.halt.is_set() and not app.stop.is_set())

        try:
            with closing(self.connect(app.path)) as db:
                status = self_voice.renew(app, db, persona, self._ask(now, self_voice.TASK), now, enabled=enabled,
                                          withdrawn=lambda room, mid: app.timeline.withdrawn(room, None, mid))
        except (cards.Unavailable, ModelError):
            status = "unavailable"
        return None if status == "few" else dict(status=status, task=self_voice.TASK)

    def run(self):
        while not self.app.halt.wait(30):
            try:
                self.step()
            except Exception:
                # Notes are optional: a bad pass must never reach the chat side.
                self.app.halt.wait(300)
