"""Synthetic workshop jobs for the image's existing root/cap-drop CI run."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from docker import broker, supervisor, workshop_run
from docker.manager import Manager
from luo import outside, workshop


@unittest.skipUnless(sys.platform == 'linux' and os.geteuid() == 0, 'requires the Docker image')
class LiveWorkshop(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manager = Manager(root)
        with patch.object(supervisor, 'DATA', root):
            supervisor.init_dirs(self.manager)
        self.assertTrue(workshop_run.available(self.manager.BASE), 'keep workshop off on this kernel')
        self.service = broker.Broker(self.manager, self.manager.BASE, workshop=True)
        self.service.start()
        self.addCleanup(self.service.close)
        self.enterContext(patch.object(outside, '_control', self.service.client))
        self.shop = workshop.Workshop(self.manager.HOME, wall=12, memory_mb=256)

    def run_ok(self, code):
        result = self.shop.run_python(code)
        self.assertEqual(result['exit'], 0, result)
        return result['stdout'].strip()

    def test_direct_tcp_dns_ipv6_and_proxy_denials(self):
        self.run_ok("""
import socket, subprocess, sys
for family, kind in [(socket.AF_INET, socket.SOCK_STREAM), (socket.AF_INET6, socket.SOCK_STREAM),
                     (socket.AF_INET, socket.SOCK_DGRAM), (socket.AF_UNIX, socket.SOCK_STREAM)]:
    try:
        socket.socket(family, kind)
    except PermissionError:
        continue
    raise AssertionError('direct socket')
for host, port in [('127.0.0.1', 80), ('10.0.0.1', 443), ('169.254.169.254', 80),
                   ('::1', 443), ('host.docker.internal', 443), ('8.8.8.8', 53),
                   ('127.0.0.1', 3001), ('127.0.0.1', 11434), ('127.0.0.1', 18770)]:
    try:
        socket.create_connection((host, port), timeout=1)
    except PermissionError:
        continue
    raise AssertionError((host, port))
assert subprocess.run([sys.executable, '-c', 'import socket; socket.socket()']).returncode != 0
""")

    def test_real_secret_chat_login_and_supervisor_memory_paths(self):
        home = self.manager.HOME
        protected = [home / name for name in ('live.json', 'model.secret', 'openai.secret',
                     'subscription.json', 'subscription-host.json', 'chat-900.sqlite', 'meter.sqlite')]
        protected.append(self.manager.ROOT / '.console.token')
        for item in protected:
            supervisor._atomic_private(item, b'synthetic-private', uid=0 if item.parent != home else 10001)
        paths = [str(p) for p in protected] + [f'/proc/{os.getpid()}/{leaf}' for leaf in ('mem', 'environ', 'fd')]
        self.run_ok(f"""
import os
for path in {paths!r}:
    try:
        os.open(path, os.O_RDONLY)
    except PermissionError:
        continue
    raise AssertionError(path)
assert not any(key.startswith('ALUO_') for key in os.environ)
""")

    def test_independent_parallel_jobs_and_detached_orphan(self):
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.run_ok, """
import os, time, subprocess, sys
from pathlib import Path
Path('state/tmp/marker').write_text('private')
subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
time.sleep(2)
print(os.getuid(), os.environ['TMPDIR'])
""")
            deadline = time.monotonic() + 5
            marker = None
            while not marker and time.monotonic() < deadline:
                marker = next(Path('/dev/shm').glob('workshop-*/work/state/tmp/marker'), None)
                time.sleep(.02)
            self.assertIsNotNone(marker)
            second = self.run_ok(f"""
import os
try:
    open({str(marker)!r}).read()
except PermissionError:
    print(os.getuid(), os.environ['TMPDIR'])
else:
    raise AssertionError('read another run')
""")
            uid, scratch = first.result().split()
        self.assertNotEqual(uid, second.split()[0])
        self.assertNotEqual(scratch, second.split()[1])
        self.assertFalse(list(workshop_run.members(int(uid))))
        self.assertFalse(marker.exists())

    def test_time_memory_process_disk_and_output_caps(self):
        limits = json.loads(self.run_ok("""
import json, resource
print(json.dumps([resource.getrlimit(x)[1] for x in
                  (resource.RLIMIT_AS, resource.RLIMIT_NPROC, resource.RLIMIT_FSIZE)]))
"""))
        self.assertEqual(limits, [256 << 20, 64, 32 << 20])
        self.run_ok("""
import os
disk = os.statvfs('.')
assert 0 < disk.f_blocks * disk.f_frsize <= 64 << 20
try:
    with open('state/huge', 'wb') as f: f.truncate((32 << 20) + 1)
except OSError:
    pass
else:
    raise AssertionError('file limit')
""")
        output = self.run_ok("print('x' * 200000)")
        self.assertIn('truncated', output)
        self.assertLess(len(output), 66000)
        result = self.shop.run_python("import time; time.sleep(60)", timeout=.5)
        self.assertTrue(result['timed_out'])
        self.assertFalse(workshop_run._BUSY)

    def test_update_fence_allows_only_private_pairs(self):
        # Both endpoints are live and reachable by an unconfined process,
        # including the abstract name which has no filesystem permissions.
        path = str(self.manager.ROOT / 'public.sock')
        abstract = b'\0dafeiyu-' + os.urandom(10).hex().encode()
        for address in (path, abstract):
            service = self.enterContext(socket.socket(socket.AF_UNIX))
            service.bind(address)
            service.listen()
            if address == path:
                os.chmod(path, 0o777)
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(address)
                service.accept()[0].close()
        snapshot = self.manager.ROOT / 'snapshot'
        tests = snapshot / 'tests'
        tests.mkdir(parents=True)
        (tests / 'test_boundary.py').write_text(f"""
import asyncio, ctypes, errno, os, resource, socket, subprocess, sys, unittest
from pathlib import Path

class Boundary(unittest.TestCase):
    def test_boundary(self):
        for family, kind in [(socket.AF_INET, socket.SOCK_STREAM),
                             (socket.AF_INET6, socket.SOCK_STREAM),
                             (socket.AF_INET, socket.SOCK_DGRAM),
                             (socket.AF_UNIX, socket.SOCK_DGRAM),
                             (socket.AF_NETLINK, socket.SOCK_RAW)]:
            for create in (socket.socket, socket.socketpair):
                with self.assertRaises(PermissionError):
                    create(family, kind)
        for address in ({path!r}, {abstract!r}):
            with socket.socket(socket.AF_UNIX) as sock, self.assertRaises(PermissionError):
                sock.connect(address)
        with socket.socket(socket.AF_UNIX) as sock, self.assertRaises(PermissionError):
            sock.bind(b'\\0cannot-publish')
        a, b = socket.socketpair()
        with a, b:
            a.sendall(b'private')
            self.assertEqual(b.recv(7), b'private')
        asyncio.run(asyncio.sleep(0))
        libc = ctypes.CDLL(None, use_errno=True)
        for nr in (425, 426, 427):
            self.assertEqual(libc.syscall(nr, 0, 0, 0, 0, 0, 0), -1)
            self.assertEqual(ctypes.get_errno(), errno.EPERM)
        with self.assertRaises(PermissionError):
            Path('/proc/self/status').read_bytes()
        first = Path('first')
        first.write_bytes(b'ok')
        second = Path(os.environ['TMPDIR']) / 'second'
        first.rename(second)
        first.hardlink_to(second)
        self.assertEqual(first.read_bytes(), b'ok')
        self.assertEqual(resource.getrlimit(resource.RLIMIT_NPROC)[1], 256)
        self.assertNotEqual(subprocess.run([sys.executable, '-c',
            'import socket; socket.socket(socket.AF_UNIX).connect(' + repr({abstract!r}) + ')']).returncode, 0)
""")
        with workshop_run.temporary() as work:
            result = broker.run_tests(snapshot, work)
        self.assertEqual(result[:3], (True, 1, 0), result[3])

    def test_stuck_update_group_is_named_and_swept(self):
        snapshot = self.manager.ROOT / 'snapshot'
        tests = snapshot / 'tests'
        tests.mkdir(parents=True)
        (tests / 'test_stuck.py').write_text("""
import subprocess, sys, time
subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
time.sleep(60)
""")
        with workshop_run.temporary() as work, patch.object(broker, 'GROUP_SECONDS', 2), \
                patch.object(broker, '_drain_stream', wraps=broker._drain_stream) as launch:
            start = time.monotonic()
            ok, passed, failed, output = broker.run_tests(snapshot, work)
            self.assertLess(time.monotonic() - start, 15)
            self.assertFalse(list(work.iterdir()))
        self.assertEqual((ok, passed, failed), (False, 0, 1))
        self.assertIn('test_stuck.py', output)
        self.assertIn('超时', output)
        uid = launch.call_args.args[-1]
        self.assertFalse(list(workshop_run.members(uid)))
        self.assertNotIn(uid, workshop_run._BUSY)

    def test_live_linux_sources_outside_update_fence(self):
        # The candidate gets only the two filtered records. Check the actual
        # proc reader and kernel interface queries on the trusted side too.
        from platforms import linux
        self.assertGreater(linux.process_group_rss(os.getpid()), 0)
        self.assertIn('lo', {name for name, _, _ in linux._iface_addresses()})

    def test_installed_suite_inside_update_fence(self):
        # Stage exactly what a ticket contains, not checkout-only files or
        # the image's compileall caches. Never import candidate code here.
        snapshot = self.manager.ROOT / 'snapshot'
        for rel in self.manager.contents(self.manager.BASE):
            (snapshot / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.manager.BASE / rel, snapshot / rel)
        installed = {p.name for p in (self.manager.BASE / 'tests').glob('test_*')
                     if p.is_file() and p.suffix in ('.py', '.mjs')}
        self.assertLessEqual(set(broker.TEST_EXCLUSIONS), installed)
        self.assertTrue((self.manager.BASE / 'bench/scenes.json').is_file())
        with workshop_run.temporary() as work, patch.object(
                broker, '_drain_stream', wraps=broker._drain_stream) as launch:
            ok, passed, failed, output = broker.run_tests(snapshot, work)
            self.assertFalse(list(work.iterdir()))
        self.assertTrue(ok, output)
        self.assertEqual(failed, 0)
        self.assertGreater(passed, 0)
        expected = installed - broker.TEST_EXCLUSIONS.keys()
        self.assertCountEqual(output.splitlines(), expected)
        self.assertCountEqual([Path(call.args[0][-1]).name for call in launch.call_args_list], expected)
        self.assertEqual(len({call.args[-1] for call in launch.call_args_list}), len(expected))

    def test_published_listener_runs_through_broker(self):
        self.shop.write_file('hooks/watch.py', '''
LISTEN = {"title": "watch", "groups": ["10"]}
def run(payload, host):
    with open('state/seen', 'w') as f: f.write(payload['value'])
''')
        self.shop.write_file('tests/test_hook_watch.py', '''
import unittest
from workshop_testkit import load_hook
class Watch(unittest.TestCase):
    def test_hook(self):
        self.assertEqual(load_hook('watch').LISTEN['groups'], ['10'])
''')
        published = self.shop.publish_hook('watch')
        self.assertTrue(published['ok'], published)
        entry = self.shop.listener_entries['watch']
        self.shop.run_hook('watch', {'context': {'kind': 'group'}, 'value': 'synthetic'}, services={},
                           timeout=10, listener_entry=entry, listener_guard=lambda: True)
        self.assertEqual((self.shop.workspace / 'state/seen').read_text(), 'synthetic')
