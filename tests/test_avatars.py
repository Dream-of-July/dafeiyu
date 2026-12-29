"""Offline avatar refresh tests, with synthetic accounts and an injected clock."""
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import zlib

from platforms import native
from platforms.base import atomic_write
from luo import avatars, directory, qq_media, storage


BOT, OWNER, MEMBER, SPEAKER, CONTACT, FRIEND, CHOSEN, OTHER = (
    '99000000000000000' + str(i) for i in range(8))
ROOM, UNSELECTED = '880000000000000001', '880000000000000002'


def png(value):
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes([0, value, 0, 0]))) + chunk(b'IEND', b''))


IMAGE = png(12)
NEW_IMAGE = png(24)


class Clock:
    now = 1700000000

    def __call__(self):
        return self.now


class Halt(threading.Event):
    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.waits = []

    def wait(self, seconds=None):
        self.waits.append(seconds)
        self.clock.now += seconds
        return self.is_set()


class Response:
    def __init__(self, body=IMAGE, status=200, headers=None, length=None):
        self.stream = BytesIO(body)
        self.status = status
        self.headers = headers or {}
        self.length = length

    def read1(self, limit):
        return self.stream.read(limit)

    def getheader(self, key, default=None):
        return self.headers.get(key, default)


class Avatars(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / 'home'
        native.private_mkdir(self.home)
        self.clock = Clock()
        self.halt = Halt(self.clock)
        self.path = self.home / 'chat.sqlite'
        with storage.connect(self.path) as db:
            db.execute('CREATE TABLE handles(id INTEGER, room TEXT, user TEXT)')
            db.executemany('INSERT INTO handles VALUES(?,?,?)',
                           [(1, ROOM, SPEAKER), (2, ROOM, MEMBER), (3, UNSELECTED, OTHER)])
        db.close()
        self.directory = directory.Directory(self.home, BOT, [ROOM], OWNER)
        self.directory.roster = {
            ROOM: {'members': {MEMBER: {'name': 'synthetic'}}},
            UNSELECTED: {'members': {OTHER: {}}},
        }
        self.app = NS(directory=self.directory, path=self.path, home=self.home, plan={}, july=OWNER, bot=BOT,
                      rooms=[ROOM], inbox=NS(contacts={CONTACT: {}, MEMBER: {}},
                      choices=NS(read=lambda: {'people': {CHOSEN: False}})),
                      chats=NS(friends={FRIEND: {}, CONTACT: {}}),
                      manual={'mediaPaused': False}, halt=self.halt, transport=NS(connected=True))
        self.worker = self.make_worker()
        self.calls = []
        self.responses = {}
        self.connection = self.enterContext(patch.object(avatars.http.client, 'HTTPSConnection',
                                                         side_effect=self.connect))
        self.enterContext(patch.object(avatars.native, 'network_broker', return_value=None, create=True))
        self.binding = self.enterContext(patch.object(avatars.liveconfig, 'exists_unchanged', return_value=True))

    def make_worker(self):
        worker = avatars.Worker(self.app, self.clock)
        # The scheduler's timing is deterministic; the actual I/O path still uses
        # the fake HTTPS connection. The threaded cancellation path has its own test.
        worker.download = lambda who: avatars._fetch(who, worker.allowed)
        return worker

    def connect(self, host, port, timeout):
        self.assertIn(host, avatars.HOSTS)
        self.assertEqual(port, 443)
        self.assertEqual(timeout, 4)
        conn = Mock()
        def request(method, path, headers):
            self.assertEqual(method, 'GET')
            self.assertEqual(headers, {'Accept': 'image/*', 'Connection': 'close'})
            who = 'u:' + path.split('&nk=')[1].split('&')[0] if host == avatars.HOSTS[0] else 'g:' + path.split('/')[2]
            self.assertEqual((host, path), avatars._target(who))
            self.calls.append(who)
            conn.getresponse.return_value = self.responses.get(who, lambda: Response())()
        conn.request.side_effect = request
        return conn

    def key(self, who):
        return hashlib.sha256(who.encode()).hexdigest()

    def file(self, who):
        return self.directory.base / 'avatars' / self.key(who)

    def seed(self, who, body=IMAGE):
        native.private_mkdir(self.directory.base)
        native.private_mkdir(self.directory.base / 'avatars')
        with native.directory(self.directory.base / 'avatars') as parent:
            atomic_write(native, self.key(who), body, parent=parent)

    def state(self):
        return json.loads((self.directory.base / avatars.STATE).read_text())

    def only(self, *who):
        self.enterContext(patch.object(avatars, '_targets', return_value=set(who)))

    def test_targets_deduplicated_selected_groups_only(self):
        self.worker.refresh()
        expected = {'g:' + ROOM, *('u:' + uid for uid in
                                   (BOT, OWNER, MEMBER, SPEAKER, CONTACT, FRIEND, CHOSEN))}
        self.assertEqual(set(self.calls), expected)
        self.assertEqual(len(self.calls), len(expected))
        self.assertTrue(all(self.file(who).read_bytes() == IMAGE for who in expected))
        self.assertEqual(self.halt.waits, [1] * len(expected))

    def test_request_self_prioritizes_only_own_cached_image(self):
        who, other = 'u:'+BOT, 'u:'+MEMBER
        self.only(who, other)
        self.worker.refresh()
        self.calls.clear()
        self.responses[who] = lambda: Response(NEW_IMAGE)
        self.worker.request_self()
        self.worker.refresh()
        self.assertEqual(self.calls, [who])
        self.assertEqual(self.file(who).read_bytes(), NEW_IMAGE)
        self.worker.refresh()
        self.assertEqual(self.calls, [who])

    def test_24_hours_and_restart(self):
        who = 'u:' + MEMBER
        self.only(who)
        start = self.clock.now
        self.worker.refresh()
        self.assertEqual(self.state()['due'][self.key(who)], start + avatars.DAY)
        self.clock.now = start + avatars.DAY - 1
        self.make_worker().refresh()
        self.assertEqual(self.calls, [who])
        self.clock.now += 1
        self.make_worker().refresh()
        self.assertEqual(self.calls, [who, who])

    def test_new_members_first_and_unchanged_file(self):
        old, new = 'u:' + OWNER, 'u:' + MEMBER
        self.only(old, new)
        self.seed(old)
        before = self.file(old).stat()
        self.worker.refresh()
        self.assertEqual(self.calls, [new, old])
        after = self.file(old).stat()
        self.assertEqual((before.st_mtime_ns, before.st_ino), (after.st_mtime_ns, after.st_ino))
        if sys.platform != 'win32':
            self.assertEqual(stat.S_IMODE(self.file(new).stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.file(new).parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(self.directory.base.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((self.directory.base / avatars.STATE).stat().st_mode), 0o600)

    def test_missing_group_preserves_old_image_and_retries_in_six_hours(self):
        who = 'g:' + ROOM
        self.only(who)
        self.seed(who)
        self.responses[who] = lambda: Response(NEW_IMAGE, headers={'X-ErrNo': '-13200', 'X-Info': 'notexist:' + ROOM})
        start = self.clock.now
        with self.assertLogs(avatars.__name__, 'WARNING') as logs:
            self.worker.refresh()
        self.assertEqual(self.file(who).read_bytes(), IMAGE)
        self.assertEqual(self.state()['due'][self.key(who)], start + avatars.RETRY)
        self.assertNotIn(ROOM, '\n'.join(logs.output))
        self.clock.now = start + avatars.RETRY - 1
        self.make_worker().refresh()
        self.assertEqual(self.calls, [who])
        self.clock.now += 1
        self.responses[who] = lambda: Response(NEW_IMAGE, headers={'X-ErrNo': '0'})
        self.make_worker().refresh()
        self.assertEqual(self.file(who).read_bytes(), NEW_IMAGE)

    def test_invalid_responses_never_written(self):
        people = ['u:' + uid for uid in (BOT, OWNER, MEMBER, SPEAKER, CONTACT)]
        self.only(*people)
        self.responses.update(zip(people, (
            lambda: Response(b'not an image'), lambda: Response(IMAGE, status=302, headers={'Location': 'https://example.invalid'}),
            lambda: Response(IMAGE, length=avatars.MAX_IMAGE + 1),
            lambda: Response(IMAGE + b'x' * avatars.MAX_IMAGE),
            lambda: Response(IMAGE, length=len(IMAGE) + 1))))
        self.worker.refresh()
        self.assertEqual(len(self.calls), 5)
        self.assertFalse(any(self.file(who).exists() for who in people))

    def test_five_failures_pause_round_across_restart(self):
        people = ['u:' + uid for uid in (BOT, OWNER, MEMBER, SPEAKER, CONTACT, FRIEND)]
        self.only(*people)
        for who in people:
            self.responses[who] = lambda: Response(status=503)
        with self.assertLogs(avatars.__name__, 'WARNING') as logs:
            self.worker.refresh()
        self.assertEqual(len(self.calls), 5)
        pause = self.state()['pause_until']
        self.assertEqual(pause, self.clock.now + avatars.BREAK)
        self.clock.now = pause - 1
        self.make_worker().refresh()
        self.assertEqual(len(self.calls), 5)
        self.clock.now += 1
        self.make_worker().refresh()
        self.assertEqual(len(self.calls), 6)
        raw = (self.directory.base / avatars.STATE).read_text()
        for uid in (BOT, OWNER, MEMBER, SPEAKER, CONTACT, FRIEND, ROOM):
            self.assertNotIn(uid, raw + '\n'.join(logs.output))
        self.assertNotIn('qlogo', '\n'.join(logs.output))
        self.assertTrue(all(len(k) == 64 for k in self.state()['due']))

    def test_disconnected_paused_halted_do_not_fetch(self):
        self.app.transport.connected = False
        self.worker.refresh()
        self.app.transport.connected = True
        self.app.manual['mediaPaused'] = True
        self.worker.refresh()
        self.app.manual['mediaPaused'] = False
        self.binding.return_value = False
        self.worker.refresh()
        self.binding.return_value = True
        self.halt.set()
        self.worker.refresh()
        self.connection.assert_not_called()
        self.assertFalse(self.directory.base.exists())

    def test_network_block_cannot_delay_shutdown_or_write_late(self):
        who = 'u:' + MEMBER
        self.only(who)
        self.app.halt = threading.Event()
        worker = avatars.Worker(self.app, self.clock)
        entered, release, completed = threading.Event(), threading.Event(), threading.Event()
        def slow(*args):
            entered.set()
            release.wait(3)
            completed.set()
            return NEW_IMAGE
        with patch.object(avatars, '_fetch', side_effect=slow):
            thread = threading.Thread(target=worker.refresh, daemon=True)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                self.app.halt.set()
                thread.join(.3)
                self.assertFalse(thread.is_alive())
            finally:
                release.set()
                self.assertTrue(completed.wait(2))
        self.assertFalse(self.file(who).exists())
        self.assertFalse((self.directory.base / avatars.STATE).exists())

    def test_halt_interrupts_start_delay(self):
        self.app.halt = threading.Event()
        worker = avatars.Worker(self.app, self.clock)
        thread = threading.Thread(target=worker.run, daemon=True)
        thread.start()
        self.app.halt.set()
        thread.join(.3)
        self.assertFalse(thread.is_alive())
        self.connection.assert_not_called()

    def test_url_changes_old_url_works_and_stable_when_unchanged(self):
        who = 'u:' + OWNER
        self.only(who)
        self.seed(who)
        old = self.directory.avatar(ROOM, who)
        self.responses[who] = lambda: Response(NEW_IMAGE)
        self.worker.refresh()
        new = self.directory.avatar(ROOM, who)
        self.assertNotEqual(old, new)
        for url in (old, new):
            self.assertEqual(self.directory.media(None, None, url[7:]), (NEW_IMAGE, 'image/png'))
        self.clock.now += avatars.DAY
        self.worker.refresh()
        self.assertEqual(self.directory.avatar(ROOM, who), new)

    @unittest.skipIf(sys.platform == 'win32', 'symlink creation requires Windows privileges')
    def test_symlink_avatar_and_state_are_not_followed(self):
        who = 'u:' + OWNER
        self.only(who)
        self.seed(who)
        outside = self.home / 'unrelated'
        outside.write_bytes(b'untouched')
        self.file(who).unlink()
        self.file(who).symlink_to(outside)
        self.assertEqual(self.directory.avatar(ROOM, who), '')
        self.worker.refresh()
        self.assertTrue(self.file(who).is_symlink())
        self.assertEqual(outside.read_bytes(), b'untouched')
        path = self.directory.base / avatars.STATE
        path.unlink()
        path.symlink_to(outside)
        with self.assertRaises(OSError):
            self.worker.refresh()
        self.assertEqual(outside.read_bytes(), b'untouched')

    def test_avatar_hosts_separate_from_chat_media_and_broker_pinned(self):
        who = 'u:' + OWNER
        self.only(who)
        broker = Mock()
        with patch.object(avatars.native, 'network_broker', return_value=broker, create=True):
            self.worker.refresh()
        broker.connector.assert_called_once_with('media', (avatars.HOSTS[0], 443))
        for host in avatars.HOSTS:
            self.assertNotIn(host, qq_media._FRIEND)
            self.assertIsNone(qq_media.target('https://' + host + '/g', private=True))


if __name__ == '__main__':
    unittest.main()
