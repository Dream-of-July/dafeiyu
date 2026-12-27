"""Synthetic workshop jobs for the image's existing root/cap-drop CI run."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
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
