"""Replay a synthetic group through the production group worker and engine."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, time

from proxy import SCENE_EXTRA, SCENE_TAIL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from luo import controls, directory, live, onebot, recall, studio, timeline

VERSION = studio.VERSION
BOT = "900000001"


class Wire:
    connected = True
    generation = 1

    def __init__(self, record):
        self.record = record
        self.sent = 0

    def resolve_image(self, *_):
        return ""

    def send(self, room, segments, guard):
        if not guard():
            return "interrupted", ""
        parts = onebot._segments(segments, room)
        text = "".join(part["data"]["text"] for part in parts if part["type"] == "text")
        self.sent += 1
        self.record(text)
        return "sent", str(900000100 + self.sent)


class GroupApp:
    def __init__(self, home, room, model, endpoint, meter, record, gateway_mode):
        self.home, self.path, self.meter = home, home / "group.db", meter
        meter.execute("CREATE TABLE ops(ts INTEGER, lane TEXT, task TEXT, outcome TEXT, "
                      "prompt INTEGER, completion INTEGER, charged INTEGER)")
        self.bot, self.rooms, self.july = BOT, (room,), "900000002"
        self.controls = dict(controls.DEFAULTS, mate=True)
        self.settings = dict(studio.DEFAULTS, schedule=[("00:00", "chat")])
        self.session = dict(lane="local", model=model, base=endpoint)
        self.gateway_mode = gateway_mode
        self.stop, self.halt, self.meter_gate = Event(), Event(), studio.CallGate()
        self.modes, self.online_until = {}, 0
        self.album = self.moderator = self.browse = self.links = None
        self.transport = Wire(record)
        self.directory = directory.Directory(home, self.bot, self.rooms, self.july)
        self.timeline = timeline.Timeline(self)
        self.review = recall.Review(self, lambda: studio.Pool(self))

    def engine(self, room, db):
        engine = studio.Studio.engine(self, room, db)
        if self.gateway_mode:
            engine.model.delegate.client.timeout = SCENE_TAIL + SCENE_EXTRA
        return engine

    def live_allowed(self, room):
        return room in self.rooms and not self.stop.is_set()


def run(scene, model, endpoint, result, wait_tail, stop):
    room = str(900001000 + scene["number"])
    with TemporaryDirectory(prefix="bench-dafeiyu-") as tmp, closing(
        sqlite3.connect(Path(tmp) / "meter.db", check_same_thread=False, isolation_level=None)
    ) as meter:
        start = monotonic()

        def record(text):
            result["replies"].append({"t": round(monotonic() - start, 3), "text": text})

        app = GroupApp(Path(tmp), room, model, endpoint, meter, record, result["gateway"])
        worker = live.Live(app, BOT, [room], app.path, app.transport)
        app.live = worker
        people = {}
        try:
            if not worker.start():
                raise RuntimeError("worker did not start")
            start = monotonic()
            for number, line in enumerate(scene["lines"], 1):
                if stop.wait(max(0, start + line["t"] - monotonic())):
                    return
                uid = people.setdefault(line["who"], str(900001100 + scene["number"] * 10 + len(people)))
                message = line["text"]
                if message.startswith("@" + scene["bot"]):
                    message = [
                        {"type": "at", "data": {"qq": BOT}},
                        {"type": "text", "data": {"text": message[1 + len(scene["bot"]):]}},
                    ]
                worker.submit(dict(
                    post_type="message", message_type="group", self_id=BOT,
                    group_id=room, user_id=uid, message_id=str(number),
                    message=message, sender={"nickname": line["who"]}, time=int(time()),
                ))
            wait_tail()
            if stop.is_set():
                return
            if not worker._running or worker._errors:
                result["error"] = "live worker failed"
            elif worker.reader.execute(
                "SELECT 1 FROM live_turns WHERE status='failed' LIMIT 1"
            ).fetchone() or studio.Pool(app).usage(int(time()))["failures"]:
                result["error"] = "live turn or model failed"
        finally:
            app.stop.set()
            worker.stop()
            if not worker.join(60):
                result["error"] = "live worker did not stop"
