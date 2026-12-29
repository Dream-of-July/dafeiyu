"""Room-scoped model adapter for the live 大肥鱼 engine."""
from __future__ import annotations

import sqlite3

from . import learning
from .model import Model, share


class Harness(Model):
    """Keep style local to one room and leave provider billing to the model.

    Feedback is processed by learning.observe after delivery. One call here
    always means one provider call, regardless of whether learning is enabled.
    """

    def __init__(self, db: sqlite3.Connection, room: str, model):
        if not isinstance(room, str) or not room or not callable(getattr(model, 'generate', None)):
            raise ValueError('room and model required')
        self.db, self.room, self.delegate = db, room, model
        self.model = getattr(model, 'model', '')
        learning.init(db)

    def generate(self, system, payload, images, now):
        # Never apply a stale preference to a public opinion, share or another
        # room. The model sees no control state, IDs or feedback from learning.
        if 'local_style' in payload:
            state = learning._state(self.db, self.room)
            if (payload.get('task') != '群聊' or payload.get('route') not in ('direct', 'follow')
                    or state['mode'] == 'off' or state['phase'] != 'active'
                    or payload['local_style'] != learning.HINTS.get(state['issue'])):
                payload = dict(payload)
                payload.pop('local_style')
        return self.delegate.generate(system, payload, images, now)

    def usage(self, now):
        read = getattr(self.delegate, 'usage', None)
        if callable(read):
            return read(now)
        empty = dict(daily_calls=0, calls=0, daily_tokens=0, charged_tokens=0, mode='tokens', unpriced_tokens=0)
        return dict(empty, share=share(empty))

    def status(self):
        return learning.status(self.db, self.room)
