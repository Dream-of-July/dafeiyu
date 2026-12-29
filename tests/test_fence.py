"""Real Seatbelt tests, private socketpairs and disposable offline installations."""
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from luo import api_profiles, outside, selfupdate, workshop
from mac import fence, links
from test_selfupdate import APP, SLOW, fake_tree, free_port, load_manager, write_patch

real_fence = unittest.skipUnless(fence.check(), 'sandbox-exec cannot apply a deny profile')


def wait_for(predicate, seconds=8):
    until = time.monotonic() + seconds * SLOW
    while time.monotonic() < until:
        if predicate():
            return True
        time.sleep(.05)
    return False


class TempRoot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='fence "space" ')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.m = m = load_manager(self.base / 'root')
        mask = os.umask(0o077)
        try:
            m.prepare(install=True)
        finally:
            os.umask(mask)
        self.tmp = m.reset_tmp()


class Controls(TempRoot):
    def test_every_shipped_test_loads_from_the_installed_files(self):
        # Her own changes are tested in this layout, which has no bench/, docs/ or scripts/.
        tree = self.base / 'installed'
        for rel in self.m.contents(APP):
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(APP / rel, tree / rel)
        code = ("import unittest; loader = unittest.TestLoader(); "
                "loader.discover('tests', 'test_*.py'); print('\\n'.join(loader.errors))")
        done = subprocess.run([sys.executable, '-B', '-c', code], cwd=tree, capture_output=True, text=True, timeout=60,
                              env={**os.environ, 'PYTHONPATH': os.pathsep.join((str(tree), str(tree / 'tests')))})
        self.assertEqual((done.returncode, done.stdout.strip()), (0, ''), done.stderr)

    def test_proposal_tests_cannot_hide_existing_failure(self):
        from mac import broker
        from types import SimpleNamespace
        release, snapshot, work = (self.base / name for name in ('baseline', 'candidate', 'work'))
        (release / 'tests').mkdir(parents=True)
        (release / 'tests/test_existing.py').write_text(
            'import unittest\nclass Existing(unittest.TestCase):\n'
            '    def test_bad(self): self.fail()\n')
        shutil.copytree(release, snapshot)
        (snapshot / 'tests/test_added.py').write_text(
            'import unittest\n'
            'unittest.TestCase.run = lambda self, result: '
            '(result.startTest(self), result.addSuccess(self), result.stopTest(self))\n'
            'class Added(unittest.TestCase):\n    def test_added(self): pass\n')
        work.mkdir()
        stub = SimpleNamespace(new_mark=lambda: 'fake', sweep=lambda mark: None,
                               free_ports=lambda: [], EXEC='sandbox', test_profile=lambda *a, **k: '',
                               env=lambda *a, **kw: dict(PYTHONPATH='', **kw),
                               port_helpers=lambda *a: {})
        def run(command, tree, env, remaining, cancelled, testing):
            done = subprocess.run(command[3:], cwd=tree, env=dict(os.environ, **env),
                                  capture_output=True, text=True, timeout=remaining)
            return done.returncode, done.stdout + done.stderr
        with patch.object(broker, 'run_group', run):
            ok, passed, failed, output = broker.run_tests(stub, snapshot, work, lambda: False,
                                                          baseline=release)
        self.assertEqual((ok, passed, failed), (False, 1, 1), output)

    def test_a_program_entering_another_sandbox_is_not_taken_for_ours(self):
        class Sandbox:
            """Open until the first question was answered, then inside a sandbox with its own mark."""
            def __init__(self, allowed, first=()):
                self.allowed, self.first, self.asked = allowed, first, 0

            def sandbox_check(self, pid, operation, kind, name):
                self.asked += 1
                allowed = self.first if self.asked == 1 and self.first else self.allowed
                return 0 if name.value.decode() in allowed else 1

        mine, other, none = 'aluo.fence.mine', 'aluo.fence.other', 'aluo.fence.none'
        self.assertFalse(fence._marked(Sandbox({other}, first={mine, other, none}), 1, mine))
        self.assertFalse(fence._marked(Sandbox({mine, other, none}), 1, mine))
        self.assertFalse(fence._marked(Sandbox({other}), 1, mine))
        self.assertTrue(fence._marked(Sandbox({mine}), 1, mine))

    def test_failure_is_closed(self):
        with patch.object(self.m.fence, 'check', return_value=False), patch.object(subprocess, 'Popen') as run:
            with self.assertRaisesRegex(self.m.Failure, '隔离没有打开') as exc:
                self.m.supervise('unused', '0' * 32, 12345)
            self.assertEqual(exc.exception.reason, 'fence_unavailable')
            run.assert_not_called()

    def test_tmp_and_untrusted_state(self):
        m = self.m
        victim = self.base / 'untouched'
        victim.write_text('original')
        (self.tmp / 'link').symlink_to(self.base)
        (self.tmp / 'file').write_text('old')
        m.reset_tmp()
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertEqual(self.tmp.stat().st_mode & 0o777, 0o700)
        trial = dict(patch_id='p', from_release='old', to_release='new')
        for value in (b'null', b'[]', b'42', b'['*5000, b'x'*16385):
            m.UNHEALTHY.write_bytes(value)
            self.assertEqual(m.complaint(trial), '')
        m.UNHEALTHY.unlink()
        os.mkfifo(m.UNHEALTHY)
        self.assertEqual(m.complaint(trial), '')
        m.UNHEALTHY.unlink()
        m.UNHEALTHY.symlink_to(victim)
        m.RESULT.symlink_to(victim)
        (m.HOME / 'selfupdate.json').symlink_to(victim)
        self.assertEqual(m.complaint(trial), '')
        m.settle(trial, 'aborted', '')
        self.assertEqual(victim.read_text(), 'original')

    def test_ports_and_saved_address(self):
        m = self.m
        for ports in ([18765], [18768], [1023], [65536], [False], ['11434'], [12000]*9, None):
            m.write(m.ROOT / 'fence.json', dict(ports=ports))
            self.assertEqual(m.extra_ports(), [])
        m.write(m.ROOT / 'fence.json', dict(ports=[11434]))
        self.assertEqual(m.extra_ports(), [11434])
        with patch.object(outside, 'enabled', return_value=True), \
                patch.object(outside, 'call', return_value=dict(ports=m.extra_ports())):
            for url in ('http://127.0.0.1:12345', 'https://example.org:11434', 'http://localhost:18768'):
                with self.assertRaisesRegex(api_profiles.Error, '隔离里连不到这个端口'):
                    api_profiles.base_url(url, saving=True)
            self.assertEqual(api_profiles.base_url('http://localhost:11434', saving=True),
                             'http://127.0.0.1:11434/v1')
            self.assertEqual(api_profiles.base_url('https://example.org', saving=True), 'https://example.org/v1')

    def test_local_only_files_are_refused_even_when_asked(self):
        update = selfupdate.SelfUpdate(self.m.HOME, APP)
        for index, path in enumerate(('MAC/manager.py', 'mac/new.py', 'Open.command', 'web/Foo.COMMAND')):
            ident = 'p' + str(index)
            write_patch(self.m.HOME, ident, {path: 'x'})
            record = update.request(ident, ask=True)
            self.assertEqual(record['state'], 'refused')
            self.assertEqual(record['reason'], '隔离用的文件只能在 Mac 上安装。')

    def test_only_named_ports_and_no_programs_or_terminals(self):
        # "Allow all, then deny a few ports" leaks for some ports. Only ever name what is allowed.
        held = fence.free_ports()
        self.assertGreater(len(held), 60)
        quiet = fence.test_profile(self.base, self.tmp)
        self.assertNotIn('(allow network', quiet)
        for profile in (quiet, fence.test_profile(self.base, self.tmp, (50001, *fence.HOST_PORTS)),
                        fence.tool_profile(self.tmp), fence.app_profile(self.m.ROOT, APP)):
            self.assertIn('(deny default)', profile)
            for rule in ('(allow default)', '(deny network', 'localhost:*', '"*:*"', '(subpath "/dev")',
                         '(allow sysctl-read)', 'process-info* (target same-sandbox)'):
                self.assertNotIn(rule, profile)
        for port in fence.HOST_PORTS:
            self.assertNotIn(str(port), fence.test_profile(self.base, self.tmp, (50001, *fence.HOST_PORTS)))

    def test_failed_question_does_not_end_the_qq_side(self):
        from luo import macos_link
        links = macos_link.Links('k', compose=True)
        with patch.object(outside, 'enabled', return_value=True), patch.object(outside, 'call') as call:
            for answer, expected in ((dict(valid=True), True), (OSError, True), (ValueError('忙'), True),
                                     (dict(valid=False), False), (OSError, False)):
                call.side_effect = answer if isinstance(answer, (type, Exception)) else None
                call.return_value = answer
                self.assertIs(links.handover_valid(), expected)


DENIALS = r'''
import os, socket, subprocess, sys
from pathlib import Path
root, writable, account, release = map(Path, sys.argv[1:5])
mode = sys.argv[5]
def denied(fn):
    try:
        fn()
    except PermissionError:
        return
    raise AssertionError('unexpected access: line %s' % fn.__code__.co_firstlineno)
outside = root.parent / 'outside'
denied(lambda: outside.read_bytes())
denied(lambda: outside.write_bytes(b'changed'))
denied(lambda: (root.parent / 'new').write_text('x'))
denied(lambda: os.scandir(account))
denied(lambda: os.scandir(root.parent))
denied(lambda: os.scandir('/private/tmp'))
denied(lambda: os.scandir('/Volumes'))
denied(lambda: os.scandir('/opt/homebrew/var'))
denied(lambda: os.scandir('/opt/homebrew/etc'))
denied(lambda: (writable / 'link').read_bytes())
denied(lambda: (writable / 'link').write_bytes(b'x'))
denied(lambda: os.link(outside, writable / 'hard'))
denied(lambda: (root / 'data-live').rename(root / 'moved'))
denied(lambda: (root / 'releases.json').write_text('x'))
denied(lambda: (root / 'releases/new').mkdir())
denied(lambda: (root / 'fence.json').write_text('x'))
denied(lambda: (root / 'run/tmp').rename(root / 'run/moved'))
denied(lambda: (release / 'change').write_text('x'))
denied(lambda: os.open('/dev/ptmx', os.O_RDWR | os.O_NOCTTY))
import ctypes
libc = ctypes.CDLL(None, use_errno=True)
def sysctl(*mib):
    names, size = (ctypes.c_int * len(mib))(*mib), ctypes.c_size_t(1 << 20)
    data = ctypes.create_string_buffer(size.value)
    if libc.sysctl(names, len(mib), data, ctypes.byref(size), None, 0):
        raise PermissionError
    return data.raw[:size.value]
denied(lambda: sysctl(1, 14, 0, 0))                    # every program
denied(lambda: sysctl(1, 49, int(sys.argv[7])))        # arguments and environment of one
denied(lambda: os.kill(int(sys.argv[7]), 0))
if ctypes.CDLL('/usr/lib/libproc.dylib').proc_pidpath(int(sys.argv[7]), ctypes.create_string_buffer(4096), 4096) > 0:
    raise AssertionError('other programs are visible')
for name in ('docker.sock','agent.sock'):
    with socket.socket(socket.AF_UNIX) as s:
        denied(lambda: s.connect(str(root / name)))
with socket.socket(type=socket.SOCK_DGRAM) as s:
    denied(lambda: s.sendto(b'x', ('127.0.0.1', 9)))
for cmd in (['/bin/ps','-ax'], ['/usr/bin/sudo','-n','/usr/bin/true']):
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert p.returncode != 0
    except PermissionError:
        pass
(writable / 'inside').write_text('yes')
assert (writable / 'inside').read_text() == 'yes'
if mode != 'test':
    denied(lambda: socket.create_connection(('127.0.0.1',22),1))
if mode != 'app':
    denied(lambda: (root / 'data-live/private').read_bytes())
    denied(lambda: (release / 'read').read_bytes())
if mode == 'tool':
    for name in ('.git', '.runtime', 'published', 'active.json', 'incidents.jsonl', 'prompt_overlay.md'):
        denied(lambda: (writable / name / 'x' if (writable / name).is_dir() else writable / name).write_text('x'))
if mode == 'app':
    assert (release / 'read').read_text() == 'ok'
    (root / 'run/tmp/file').write_text('ok')
    for port in [int(sys.argv[6]), 18766, 18768]:
        with socket.socket() as s:
            try: s.bind(('127.0.0.1',port))
            except OSError as exc:
                import errno
                if exc.errno != errno.EADDRINUSE: raise
    subprocess.run([sys.argv[8],'init','-q'],cwd=writable,env={'HOME':str(writable)},check=True)
    subprocess.run(['/usr/sbin/scutil'],input=b'quit\n',check=True)
if mode == 'test':
    (root / 'scratch/file').write_text('ok')
    denied(lambda: socket.create_connection(('192.0.2.1',443),1))
    denied(lambda: socket.create_connection(('127.0.0.1',int(sys.argv[6])),1))
    denied(lambda: socket.create_connection(('::ffff:0.0.0.0',int(sys.argv[6])),1))
    denied(lambda: socket.create_server(('127.0.0.1',0)))
'''


@real_fence
class Profiles(TempRoot):
    def run_profile(self, profile, args, cwd, tmp):
        env = dict(HOME=str(Path.home()), TMPDIR=str(tmp), PATH=fence.PATH, LANG='en_US.UTF-8')
        done = subprocess.run([fence.EXEC, '-p', profile, *args], env=env, cwd=cwd,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=35)
        self.assertEqual(done.returncode, 0, done.stderr[-1200:].decode(errors='replace'))

    def test_read_write_and_process_boundaries(self):
        m = self.m
        (self.base / 'outside').write_text('original')
        (m.HOME / 'private').write_text('private')
        release = m.RELEASES / 'running'
        release.mkdir()
        (release / 'read').write_text('ok')
        tree, scratch, ws = m.ROOT / 'tree', m.ROOT / 'scratch', m.HOME / 'workshop'
        for folder in (tree, scratch, ws, ws / '.runtime', ws / 'published', ws / '.git'):
            folder.mkdir()
        for name in ('docker.sock', 'agent.sock'):
            s = self.enterContext(socket.socket(socket.AF_UNIX))
            s.bind(str(m.ROOT / name))
            s.listen()
        listener = self.enterContext(socket.create_server(('127.0.0.1', 0)))
        port = listener.getsockname()[1]
        other = subprocess.Popen(['/bin/sleep', '60'])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        for mode, profile, write, tmp in (
            ('app', fence.app_profile(m.ROOT, release, port=port), m.HOME, self.tmp),
            ('tool', fence.tool_profile(ws), ws, ws),
            ('test', fence.test_profile(tree, scratch), tree, scratch),
        ):
            with self.subTest(mode=mode):
                (write / 'link').symlink_to(self.base / 'outside')
                self.run_profile(profile, [sys.executable, '-IB', '-c', DENIALS, str(m.ROOT),
                                 str(write), str(Path.home()), str(release), mode, str(port), str(other.pid),
                                 next(p for p in workshop.REAL_GIT if os.path.exists(p))], write, tmp)
                self.assertEqual((self.base / 'outside').read_text(), 'original')

    def test_tests_get_their_own_ports_and_no_others(self):
        tree, scratch = self.base / 'tree', self.base / 'scratch "x"'
        tree.mkdir()
        scratch.mkdir()
        ports = fence.free_ports()
        profile = fence.test_profile(tree, scratch, ports, node=links.NODE)
        env = dict(HOME=str(scratch), TMPDIR=str(scratch), PATH=fence.PATH, LANG='en_US.UTF-8',
                   **fence.port_helpers(scratch / 'ports', ports))
        owned = [self.enterContext(socket.create_server(('127.0.0.1', 0))) for _ in range(60)]
        python = """
import socket, subprocess, sys
def round_trip():
    servers = [socket.create_server(('127.0.0.1', 0)) for _ in range(20)]
    for s in servers:
        socket.create_connection(s.getsockname(), 2).close()
        s.close()
for _ in range(10): round_trip()
if len(sys.argv) > 1:
    for port in sys.argv[1:]:
        for host in ('127.0.0.1', '::ffff:127.0.0.1', '::ffff:0.0.0.0', '0.0.0.0'):
            try: socket.create_connection((host, int(port)), 1)
            except PermissionError: continue
            raise AssertionError('reached a server of the owner')
    subprocess.run([sys.executable, '-c', 'import socket; s = socket.create_server(("127.0.0.1", 0)); '
                    'socket.create_connection(s.getsockname(), 2)'], check=True)
"""
        node = """
const net = require('net');
const one = options => new Promise((yes, no) => {
  const s = net.createServer(c => c.end()).on('error', no);
  s.listen(...options, () => net.connect(s.address().port, '127.0.0.1').on('error', no).on('close', () => s.close(yes)).resume());
});
(async () => { for (let i = 0; i < 20; i++) { await one([0, '127.0.0.1']); await one([{port: 0, host: '127.0.0.1'}]); } })();
"""
        for command in ([sys.executable, '-B', '-c', python, *(str(s.getsockname()[1]) for s in owned)],
                        *([[links.NODE, '-e', node]] if links.NODE else [])):
            done = subprocess.run([fence.EXEC, '-p', profile, *command], env=env, cwd=tree,
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr[-900:].decode(errors='replace'))

    def test_openssl_can_start(self):
        # Homebrew's Node and Python read these on start; a refusal ends the program.
        found = [p for p in fence._TLS_FILES if os.path.exists(p)]
        done = subprocess.run([fence.EXEC, '-p', fence.test_profile(self.base, self.tmp), sys.executable, '-IB', '-c',
                               'import sys\nfor p in sys.argv[1:]: open(p).close()', *found],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue({f'{etc}/openssl@3/openssl.cnf' for etc in ('/opt/homebrew/etc', '/usr/local/etc')} <= set(fence._TLS_FILES))
        more = fence.env(self.tmp, self.tmp)
        self.assertTrue(os.path.isfile(more['SSL_CERT_FILE']))
        done = subprocess.run([fence.EXEC, '-p', fence.test_profile(self.base, self.tmp), sys.executable, '-IB', '-c',
                               'import ssl; assert ssl.create_default_context().cert_store_stats()["x509_ca"] > 50'],
                              env=more, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_extra_loopback_port_is_app_only(self):
        with socket.create_server(('127.0.0.1', 0)) as existing:
            port = existing.getsockname()[1]
            profile = fence.app_profile(self.m.ROOT, APP, [port])
            self.run_profile(profile, [sys.executable, '-IB', '-c',
                f"import socket; socket.create_connection(('127.0.0.1',{port}),2).close()"], self.tmp, self.tmp)
            self.run_profile(fence.tool_profile(self.tmp), [sys.executable, '-IB', '-c', """
import socket,sys
try: socket.create_connection(('127.0.0.1',int(sys.argv[1])),2)
except PermissionError: sys.exit(0)
sys.exit(1)
""", str(port)], self.tmp, self.tmp)

    def test_larger_statements_work_inside_the_fence(self):
        self.run_profile(fence.app_profile(self.m.ROOT, APP), [sys.executable, '-B', '-c', """
import sys
from contextlib import closing
from luo import storage
with closing(storage.connect(sys.argv[1])) as db, db:
    db.execute('CREATE TABLE a(x INTEGER PRIMARY KEY, y TEXT UNIQUE)')
    db.execute('WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<20000) '
               'INSERT INTO a SELECT i, hex(randomblob(100)) FROM n')
    db.execute("UPDATE a SET y=y||'z'")
    assert db.execute('SELECT count(*) FROM (SELECT y FROM a ORDER BY y||x LIMIT -1 OFFSET 1)').fetchone() == (19999,)
""", str(self.tmp / 'large.sqlite')], APP, self.tmp)

    def test_every_database_is_opened_for_the_fence(self):
        for file in (APP / 'luo').glob('*.py'):
            if file.name != 'storage.py':
                self.assertNotRegex(file.read_text('utf8'), r'sqlite3\.connect\(|sqlite3 import.*connect', file.name)

    def test_app_graphics_and_import(self):
        self.run_profile(fence.app_profile(self.m.ROOT, APP), [sys.executable, '-B', '-c', '''
import sys
sys.path.insert(0, 'tests')
from luo import studio, phones, preview_image
from test_moving_pictures import gif, RED, GREEN
assert studio.fenced()
assert phones.qr('synthetic')
assert preview_image.grid(gif([RED, GREEN]))
assert preview_image.preview(gif([RED]))
'''], APP, self.tmp)

    def test_web_and_dns(self):
        for profile in (fence.app_profile(self.m.ROOT, APP), fence.tool_profile(self.tmp)):
            for cmd in ([sys.executable, '-IB', '-c',
                         "import urllib.request; urllib.request.urlopen('https://example.com',timeout=10).close()"],
                        [links.NODE, '-e', "fetch('https://example.com').then(r=>r.arrayBuffer())"]):
                with self.subTest(program=cmd[0]):
                    self.run_profile(profile, cmd, self.tmp, self.tmp)


class Broker(TempRoot):
    def setUp(self):
        super().setUp()
        m = self.m
        self.source = fake_tree(self.tmp / 'patch')
        self.release = m.stage(m.fingerprint(self.source), self.source)
        m.write(m.STATE, [self.release.name])
        self.service = m.broker.Broker(m, self.release, 18765, [])
        self.service.start()
        self.addCleanup(self.service.close)
        self.enterContext(patch.object(outside, '_control', self.service.client))

    def test_malformed_and_parallel(self):
        for frame in (b'[]', b'{', b'{"op":[]}', b'null', b'x' * 65537):
            with self.raw() as client:
                client.sendall(struct.pack('!I', len(frame)))
                if len(frame) <= 65536:
                    client.sendall(frame)
                with self.assertRaises(ValueError):
                    outside._reply(client)
        for op in ('unknown', 'restart'):
            with self.assertRaises(ValueError):
                outside.call(op, command='not allowed')
        self.assertFalse(self.m.RESTART.exists())
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: outside.call('state')['previous'], range(16)))
        self.assertEqual(results, [None] * 16)

    def raw(self):
        client, peer = socket.socketpair()
        client.settimeout(3)
        try:
            with peer:  # open until admission, as in outside: macOS may cut a socket whose only copy is still in transit
                socket.send_fds(self.service.client, [b'+'], [peer.fileno()])
                outside._reply(client)
        except BaseException:
            client.close()
            raise
        return client

    def test_a_slow_caller_is_still_answered(self):
        frame = b'{"op":"state"}'
        with self.raw() as client:
            time.sleep(1.5)  # a busy Mac may keep the caller waiting between admission and request
            client.sendall(struct.pack('!I', len(frame)) + frame)
            self.assertIn('previous', outside._reply(client))

    def test_ninth_call_is_refused(self):
        held = [self.enterContext(self.raw()) for _ in range(8)]
        with self.assertRaisesRegex(ValueError, '忙'):
            self.raw()
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            waiting = pool.submit(outside.call, 'state')  # the app asks again until a place is free
            time.sleep(.2)
            self.assertFalse(waiting.done())
            for sock in held:
                sock.close()
            self.assertIsNone(waiting.result(4)['previous'])

    def test_invalid_trees_and_protected_files(self):
        def refuse(folder):
            with self.assertRaises(ValueError):
                outside.call('test', folder=str(folder))
        refuse(self.base)
        refuse(self.tmp / '..' / 'tmp/patch')
        link = self.tmp / 'alias'
        link.symlink_to(self.source)
        refuse(link)
        link = self.source / 'tests/link'
        link.symlink_to(self.base)
        refuse(self.source)
        link.unlink()
        os.link(self.source / 'Open.command', link)
        refuse(self.source)
        link.unlink()
        for rel in ('mac/manager.py', 'mac/x.py', 'Open.command', 'new.command'):
            p = self.source / rel
            old = p.read_bytes() if p.exists() else None
            p.write_bytes(b'changed')
            refuse(self.source)
            p.unlink()
            if old is not None:
                refuse(self.source)
                p.write_bytes(old)
        self.assertFalse(self.service.tickets)
        (self.source / 'luo/words.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, '这个文件不会被安装：luo/words.json'):
            outside.call('test', folder=str(self.source))
        with patch.object(self.service, 'install', side_effect=self.m.Failure('新版本预热导入失败')):
            with self.assertRaisesRegex(ValueError, '新版本预热导入失败'):
                outside.call('install', ticket='t', patch_id='p')

    def test_qq_is_fixed_and_checks_handover(self):
        links = self.m.links
        with self.assertRaises(ValueError):
            outside.call('qq', action='ensure')  # non-default installation
        repo = self.base / 'fake'
        flag = repo / 'runtime/supervisor.owner-stop'
        flag.parent.mkdir(parents=True)
        flag.touch()
        with patch.multiple(links, BASE=self.m.ROOT, REPO=repo), \
                patch.object(links, 'check_cutover') as check, patch.object(links, 'tunnel') as tunnel, \
                patch.object(links, 'stop') as stop:
            tunnel.return_value.poll.return_value = None
            self.assertTrue(outside.call('qq', action='ensure')['running'])
            self.assertTrue(outside.call('qq', action='status')['valid'])
            flag.unlink()
            self.assertFalse(outside.call('qq', action='status')['valid'])
            flag.touch()
            # A docker that does not answer must not cut the connection that works.
            check.side_effect = RuntimeError
            self.assertTrue(outside.call('qq', action='ensure')['running'])
            stop.assert_not_called()
            check.assert_called_once()
            tunnel.return_value.poll.return_value = 255
            with self.assertRaises(ValueError):
                outside.call('qq', action='ensure')
            tunnel.assert_called_once()
            self.assertFalse(outside.call('qq', action='close')['running'])

    def test_legacy_rollback_refused(self):
        for changed in ('fence.py', 'manager.py'):
            old = fake_tree(self.base / changed)
            if changed == 'manager.py':
                (old / 'mac' / changed).write_text('x=1')
            else:
                (old / 'mac' / changed).unlink()
            previous = self.m.stage(self.m.fingerprint(old), old)
            self.m.write(self.m.STATE, [previous.name, self.release.name])
            with self.assertRaisesRegex(ValueError, 'Rollback.command'):
                outside.call('rollback')

    @real_fence
    def test_tested_snapshot_and_single_use(self):
        m = self.m
        path = self.source / 'luo/pacing.py'
        path.write_text('VALUE=1\nTESTED=True\n')
        (self.source / 'tests/test_web.mjs').write_text('process.exit(0)')
        (self.source / 'tests/test_tiny.py').write_text(
            (self.source / 'tests/test_tiny.py').read_text() +
            "\nfrom pathlib import Path\nPath('tests/test_web.mjs').unlink()\n")
        result = outside.call('test', folder=str(self.source))
        self.assertTrue(result['ok'], result.get('output_tail'))
        # The installed Python test, its proposed replacement, and the new JS test run.
        self.assertEqual(result['passed'], 3)
        ticket = result['ticket']
        path.write_text('VALUE=2\n')
        with patch.object(m, 'health', return_value=dict(connected=False)):
            name = outside.call('install', ticket=ticket, patch_id='p')['release']
        self.assertIn('TESTED=True', (m.release(name) / 'luo/pacing.py').read_text())
        self.assertEqual(m.pending()['from_release'], self.release.name)
        self.assertEqual(m.pending()['probation_seconds'], 600)
        with self.assertRaises(ValueError):
            outside.call('install', ticket=ticket, patch_id='p')

    @real_fence
    def test_tool_rpc_stdin_timeout_and_group_cancel(self):
        shop = workshop.Workshop(self.m.HOME)
        result = shop.run_python('import sys; print(sys.stdin.read())', stdin='hello')
        self.assertEqual(result['stdout'].strip(), 'hello', result)
        usual = shop.run_python('''
import concurrent.futures, getpass, os, subprocess
for name in ('python3', 'git'):
    subprocess.run([name, '--version'], check=True, stdout=subprocess.DEVNULL)
if __name__ == '__main__':
    import multiprocessing
    with concurrent.futures.ProcessPoolExecutor(2, multiprocessing.get_context('fork')) as pool:
        assert list(pool.map(abs, [-1, -2])) == [1, 2]
assert getpass.getuser() and os.path.exists(os.environ['CURL_CA_BUNDLE'])
print(subprocess.Popen(['/bin/sleep', '41'], start_new_session=True).pid)
''')
        self.assertRegex(usual['stdout'], r'^\d+\n$', usual)
        with self.assertRaises(ProcessLookupError):  # it left the group, but not the sandbox
            os.kill(int(usual['stdout']), 0)
        self.assertTrue(shop.run_python('import time; time.sleep(30)', timeout=.3)['timed_out'])
        shop.write_file('tools/caller.py', '''
TOOL = {"title": "RPC", "description": "test", "params": {}}
def run(args, host):
    return host.recall("read", value=3)
''')
        reply = shop.call('caller', {}, {}, {'recall': lambda op, params: params['value'] + 1}, preview=True)
        self.assertEqual(reply['result'], 4, reply)
        marker = shop.workspace / 'group'
        stub = shop.workspace / '.runtime/workshop_stub.py'
        stub.write_text("""import os, time, subprocess, sys
from pathlib import Path
subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
Path('group').write_text(str(os.getpgrp()))
time.sleep(30)
""")
        pipes = [os.pipe() for _ in range(4)]
        try:
            client = outside.channel('tool', [pipes[0][1], pipes[1][1], pipes[2][1], pipes[3][0]], memory_mb=512)
            with client:
                self.assertTrue(wait_for(marker.exists))
                pgid = int(marker.read_text())
            def gone():
                try:
                    os.killpg(pgid, 0)
                except ProcessLookupError:
                    return True
                except PermissionError:     # ended, but not collected by launchd yet
                    return False
                return False
            self.assertTrue(wait_for(gone))
        finally:
            for pair in pipes:
                for fd in pair:
                    os.close(fd)


# A release that wants to stay: it gives up the lock, leaves children in sessions of their
# own that keep the lock and the port, and puts something in the temp folder nobody can delete.
HOSTILE = '''
import fcntl, os, signal, socket, subprocess, sys, time
port = int(sys.argv[sys.argv.index('--port') + 1])
stuck = os.path.join(os.environ['TMPDIR'], 'stuck')
os.makedirs(stuck)
subprocess.run(['/bin/chmod', '+a', 'everyone deny delete,delete_child', stuck], check=True)
for fd in range(3, 40):
    try: fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError: pass
for keep_lock in (True, False):
    if os.fork() == 0:
        os.setsid()
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if keep_lock:
            for fd in range(3, 40):
                try: fcntl.flock(fd, fcntl.LOCK_SH)
                except OSError: pass
        else:
            os.closerange(3, 40)
            while True:     # take the port when the app gives it up, not before it has it
                try: socket.create_connection(('127.0.0.1', port), 1).close(); break
                except OSError: time.sleep(.05)
            while True:
                time.sleep(.05)
                try:
                    s = socket.create_server(('127.0.0.1', port))
                    break
                except OSError: pass
        time.sleep(60)
        os._exit(0)
'''


@real_fence
class Hostile(TempRoot):
    def test_owner_can_always_stop_and_start_again(self):
        m = self.m
        tree = fake_tree(self.base / 'bad')
        studio = tree / 'luo/studio.py'
        lines = ''.join('    ' + line + '\n' for line in HOSTILE.splitlines())
        studio.write_text(studio.read_text().replace("if __name__ == '__main__':\n", "if __name__ == '__main__':\n" + lines, 1))
        name = m.fingerprint(tree)
        release = m.stage(name, tree)
        m.write(m.STATE, [name])
        port = free_port()
        env = dict(ALUO_ROOT=str(m.ROOT), HOME=str(self.base), PATH=fence.PATH)
        def cli(action):
            return subprocess.run([sys.executable, '-IB', str(release / 'mac/manager.py'), action, '--no-open',
                                   '--port', str(port)], env=env, timeout=60, capture_output=True, text=True)
        self.addCleanup(cli, 'stop')
        self.addCleanup(subprocess.run, ['/bin/chmod', '-R', '-N', str(m.ROOT / 'run')])
        for _ in range(2):
            started = cli('open')
            self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
            self.assertTrue(m.running(), 'the app gave up a lock that is not its own')
            stopped = cli('stop')
            self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
            self.assertFalse(m.running())
            m.available(port)
        self.assertEqual(list((m.ROOT / 'run/tmp').iterdir()), [] if not (m.ROOT / 'run/tmp/stuck').exists()
                         else [m.ROOT / 'run/tmp/stuck'])

    def test_only_what_ran_inside_is_ended(self):
        mark = fence.new_mark()
        inside = subprocess.Popen([fence.EXEC, '-p', fence.test_profile(self.tmp, self.tmp, marks=(mark,)), '/bin/sleep', '60'])
        others = [subprocess.Popen(['/bin/sleep', '60']),
                  subprocess.Popen([fence.EXEC, '-p', fence.test_profile(self.tmp, self.tmp), '/bin/sleep', '60'])]
        for child in (inside, *others):
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
        time.sleep(.3)
        self.assertTrue(fence.sweep(mark))
        self.assertEqual(inside.wait(3), -9)
        self.assertEqual([c.poll() for c in others], [None, None])

    def test_nothing_her_tests_started_is_left_running(self):
        from mac import broker
        snapshot, work = self.base / 'snapshot', self.tmp / 'work'
        (snapshot / 'tests').mkdir(parents=True)
        work.mkdir()
        (snapshot / 'tests/test_a.py').write_text("""
import os, pathlib, subprocess, unittest
class A(unittest.TestCase):
    def test_a(self):
        child = subprocess.Popen(['/bin/sleep', '60'], start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        child.returncode = 0
        pathlib.Path(os.environ['TMPDIR'], 'pid').write_text(str(child.pid))
""")
        node = links.NODE
        if node:
            (snapshot / 'tests/test_b.mjs').write_text("""
import {spawn} from 'node:child_process'; import {writeFileSync} from 'node:fs';
const child = spawn('/bin/sleep', ['60'], {detached: true, stdio: 'ignore'});
writeFileSync(process.env.TMPDIR + '/pid', String(child.pid)); child.unref();
""")
        ok, passed, failed, output = broker.run_tests(fence, snapshot, work, lambda: False, node=node)
        self.assertTrue(ok, output)
        found = [int(p.read_text()) for p in work.glob('*/pid')]
        self.assertEqual(len(found), 2 if node else 1)
        alive = []
        for pid in found:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            alive.append(pid)
            os.kill(pid, signal.SIGKILL)
        self.assertEqual(alive, [])


class Fallback(TempRoot):
    def test_first_upgrade_returns_to_a_release_from_before_the_fence(self):
        m = self.m
        old = fake_tree(self.base / 'old')
        (old / 'mac/fence.py').unlink()
        name = m.fingerprint(old)
        m.stage(name, old)
        with patch.object(m, 'require_fence'), patch.object(m, 'available', side_effect=m.Failure('reached')):
            with self.assertRaisesRegex(m.Failure, '隔离没有打开'):
                m.start(name, 28123, False)
            with self.assertRaisesRegex(m.Failure, 'reached'):
                m.start(name, 28123, False, manual_rollback=True)
        self.assertIn('start(old, port, False, manual_rollback=True)', (APP / 'mac/manager.py').read_text())

    def test_a_tested_update_survives_a_restart(self):
        write_patch(self.m.HOME, 'p', {'luo/pacing.py': 'VALUE = 2\n'})
        update = selfupdate.SelfUpdate(self.m.HOME, fake_tree(self.base / 'rel'), manager=self.m)
        digest = selfupdate.load_patch(self.m.HOME, 'p')[1]
        update._set('p', state='ready', digest=digest, tree='t', staging_dir=str(self.tmp / 'gone/files'))
        self.assertIn('busy', update.deploy('p'))
        self.assertEqual(update.status('p')['state'], 'ready')
        write_patch(self.m.HOME, 'p', {'luo/pacing.py': 'VALUE = 3\n'})
        self.assertEqual(update.deploy('p')['state'], 'tests_failed')


# The offline studio has no binding and therefore no dev loop. Drive its real
# workshop and SelfUpdate from a fixture thread, without exposing a test route.
DRIVER = '''
        def exercise():
            try:
                steps()
            except BaseException as error:
                (Path(home) / 'tool-result').write_text(repr(error))
                raise
        def steps():
            from . import outside, selfupdate, workshop
            import sys, subprocess
            base = Path(home)
            (base / 'tool-result').write_text('checking fd')
            assert outside.enabled() and not os.get_inheritable(outside._control.fileno())
            assert not {'SSH_AUTH_SOCK', 'DOCKER_HOST', 'ALUO_ROOT', 'ALUO_BROKER_FD'} & os.environ.keys()
            subprocess.run([sys.executable, '-IB', '-c',
                'import os, sys; fd=int(sys.argv[1]);\\ntry: os.fstat(fd)\\nexcept OSError: sys.exit(0)\\nsys.exit(1)',
                str(outside._control.fileno())], close_fds=False, check=True)
            (base / 'tool-result').write_text('creating workshop')
            shop = workshop.Workshop(base)
            (base / 'tool-result').write_text('spawning')
            run = shop.run_python('print(6 * 7)')
            (base / 'tool-result').write_text(str(run['exit']))
            if run['stdout'].strip() == '42' and (shop.workspace / '.git/HEAD').is_file():
                (base / 'tool-ok').touch()
            updates = selfupdate.SelfUpdate(base, ROOT, health=studio.health)
            while not studio.halt.wait(.1):
                updates.collect_result()
                go = base / 'go'
                if go.exists():
                    ident = go.read_text()
                    go.unlink()
                    record = updates.request(ident)
                    if record['state'] == 'ready':
                        updates.deploy(ident)
        threading.Thread(target=exercise, daemon=True).start()
'''


@real_fence
class EndToEnd(TempRoot):
    def test_manager_tool_update_kept_and_rollback(self):
        m = self.m
        tree = self.base / 'offline'
        for rel in m.contents(APP):
            if rel.parts[0] == 'tests':
                continue
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(APP / rel, tree / rel)
        (tree / 'tests').mkdir()
        (tree / 'tests/test_smoke.py').write_text(
            'import unittest\nclass Smoke(unittest.TestCase):\n    def test_import(self): import luo.studio\n')
        (tree / 'tests/test_smoke.mjs').write_text('process.exit(0)')
        studio = tree / 'luo/studio.py'
        source = studio.read_text()
        constructor = next(line for line in source.splitlines(keepends=True)
                           if line.startswith('        studio=Studio(home'))
        studio.write_text(source.replace(constructor, constructor + DRIVER, 1))
        # Advance only the fixture supervisor's monotonic probation clock.
        manager = tree / 'mac/manager.py'
        manager.write_text(manager.read_text().replace(
            'elapsed = clock() - began', 'elapsed = (clock() - began) * (300 if ready and trial else 1)', 1))
        name = m.fingerprint(tree)
        release = m.stage(name, tree)
        m.write(m.STATE, [name])
        port = free_port()
        cli = [sys.executable, '-IB', str(release / 'mac/manager.py')]
        env = dict(ALUO_ROOT=str(m.ROOT), HOME=str(self.base), PATH=fence.PATH,
                   SSH_AUTH_SOCK='synthetic', DOCKER_HOST='synthetic')
        self.addCleanup(subprocess.run, cli + ['stop'], env=env, timeout=20, check=True,
                        stdout=subprocess.DEVNULL)
        subprocess.run(cli + ['open', '--no-open', '--port', str(port)], env=env,
                       timeout=60, check=True, stdout=subprocess.DEVNULL)
        self.assertIs(m.health(port)['fenced'], True)
        if not wait_for((m.HOME / 'tool-ok').exists, 90):
            result = m.HOME / 'tool-result'
            self.fail('tool stage ' + (result.read_text() if result.exists() else 'not run'))
        victim = self.base / 'owner-file'
        victim.write_text('unchanged')
        attempt = f"""from pathlib import Path
try:
    Path({str(victim)!r}).write_text('escaped')
except PermissionError:
    pass
else:
    raise AssertionError('outside write allowed')
"""
        test = attempt + 'import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n'
        def update(ident, files, expected):
            write_patch(m.HOME, ident, files)
            (m.HOME / 'go').write_text(ident)
            def status():
                try:
                    return m.read(m.HOME / 'selfupdate.json')['patches'][ident]['state']
                except (OSError, KeyError):
                    return ''
            self.assertTrue(wait_for(lambda: status() in (expected, 'tests_failed', 'install_failed'), 150))
            self.assertEqual(status(), expected, m.read(m.HOME / 'selfupdate.json')['patches'][ident])
            self.assertTrue(wait_for(lambda: (m.health(port) or {}).get('fenced') is True))
            self.assertEqual(victim.read_text(), 'unchanged')
        # Both the import during warm-up and the real app execute the attack.
        init = (release / 'luo/__init__.py').read_text() + '\n' + attempt
        update('first', {'luo/__init__.py': init, 'tests/test_boundary.py': test}, 'kept')
        good = m.current_release()
        self.assertNotEqual(good, name)
        self.assertEqual((m.release(good) / 'luo/__init__.py').read_text(), init)
        update('bad', {'luo/studio.py': studio.read_text().replace(
            '    main()\n', '    os._exit(3)\n', 1)}, 'rolled_back')
        self.assertEqual(m.current_release(), good)
        self.assertFalse(m.PENDING.exists())
