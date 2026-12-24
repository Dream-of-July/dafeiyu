"""Only temporary releases, synthetic stderr and loopback listeners."""
import ipaddress
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from test_selfupdate import STUB, fake_tree, free_port, load_manager, selfupdate
from mac import broker, links as link, fence


LISTENER = """
import signal, socket, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
s = socket.socket()
s.bind(('127.0.0.1', int(sys.argv[-1])))
s.listen()
print('ready', flush=True)
time.sleep(12)
"""
CRASH = """
import subprocess, sys
p = subprocess.Popen([sys.executable, '-c', %r, sys.argv[-1]], stdout=subprocess.PIPE)
assert p.stdout.readline()
from pathlib import Path
Path(sys.argv[sys.argv.index('--home') + 1], 'listener').write_text(str(p.pid))
print('x' * 1100000 + ' OMIT', file=sys.stderr)
for i in range(30): print('frame', i, file=sys.stderr)
for word in ('Key', 'TOKEN', 'secret', 'sk-'): print(word + ' OMIT', file=sys.stderr)
raise RuntimeError('startup failed')
""" % LISTENER


class OrphanGateway(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'Application Support/ALuo'
        self.root.parent.mkdir()
        self.enterContext(patch.dict(os.environ, ALUO_ROOT=str(self.root)))
        self.m = load_manager(self.root)
        self.m.RELEASES.mkdir(parents=True)
        self.m.HOME.mkdir(mode=0o700)
        self.m.END_GRACE = .15
        self.port = free_port()

    def stage(self, name, script):
        tree = fake_tree(self.root.parent / name)
        (tree / 'luo/studio.py').write_text(script)
        return self.m.stage(self.m.fingerprint(tree), tree)

    def supervise(self, tree, probe):
        m = self.m
        m.SOURCE = tree
        # The stand-in listens on a random loopback port. Only its recorded
        # child is eligible here. Production identification is tested separately.
        def cleanup():
            marker = m.HOME / 'listener'
            if marker.exists() and link.port_up(self.port):
                pid = int(marker.read_text())
                link.reap(self.port, lambda port: pid if link.port_up(port) else None)
        with patch.object(signal, 'signal'), patch.object(m, 'reap_leftovers', cleanup):
            m.supervise(tree.name, 'a'*32, self.port, probe=probe)

    @unittest.skipUnless(fence.check(), "requires an outer supervisor with process inspection")
    def test_crash_cleans_stubborn_listener_and_logs_filtered_tail(self):
        log = self.root / 'serve-crash.log'
        log.write_bytes(b'x' * 65536)
        self.supervise(self.stage('bad', CRASH), lambda port: None)
        self.assertFalse(link.port_up(self.port))
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        self.assertEqual(log.with_suffix('.log.1').stat().st_size, 65536)
        body = log.read_text()
        self.assertIn('startup failed', body)
        self.assertIn('frame 29', body)
        self.assertNotIn('frame 0', body)
        self.assertNotIn('OMIT', body)
        self.assertEqual(len(body.splitlines()), 21)
        raw = self.root / 'serve-stderr.log'
        self.assertEqual(raw.stat().st_mode & 0o777, 0o600)
        self.assertEqual(raw.stat().st_size, 0)

    @unittest.skipUnless(fence.check(), "requires an outer supervisor with process inspection")
    def test_probation_crash_releases_port_before_old_starts(self):
        m = self.m
        old = self.stage('old', STUB % 'old')
        new = self.stage('new', CRASH)
        m.write(m.STATE, [old.name, new.name])
        m.write(m.PENDING, dict(from_release=old.name, to_release=new.name, patch_id='p'))
        u = selfupdate.SelfUpdate(m.HOME, old, manager=m)
        u._set('p', state='restarting', asked=True, release=new.name, from_release=old.name)
        seen = []
        def probe(port):
            if m.read(m.LIVE)['release'] == old.name and (m.health(port) or {}).get('mode') == 'old':
                seen.append(old.name)
                (m.ROOT / ('stop-' + 'a'*32)).touch()
                return dict(app='ALuo', version='1.0')
        self.supervise(new, probe)
        self.assertEqual(seen, [old.name])
        self.assertEqual(m.read(m.STATE), [old.name])
        self.assertEqual(u.status('p')['state'], 'rolled_back')
        self.assertTrue(u.status('p')['reason'])
        self.assertEqual(u.collect_result()['outcome'], 'rolled_back')
        self.assertFalse(link.port_up(self.port))

    def test_refuses_other_listener(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', self.port))
            sock.listen()
            with patch.object(os, 'kill') as kill:
                with self.assertRaisesRegex(RuntimeError, str(self.port)):
                    link.launch([link.NODE, str(link.GATEWAY), 'serve', str(link.LIVE)], self.port)
                kill.assert_not_called()

    @unittest.skipUnless(shutil.which('node'), 'requires node')
    @unittest.skipUnless(fence.check(), "requires an outer supervisor with process inspection")
    def test_reaps_only_orphan_for_same_home(self):
        node = shutil.which('node')
        for name in ('a', 'b'):
            path = self.m.RELEASES / ('1.0-' + name*20) / 'web/plan.mjs'
            path.parent.mkdir(parents=True)
            path.write_text("import net from 'node:net'; net.createServer(s=>s.end()).listen("
                            + str(self.port) + ", '127.0.0.1'); setTimeout(()=>process.exit(),12000)")
            if name == 'a':
                subprocess.run([sys.executable, '-c', 'import subprocess,sys; subprocess.Popen(sys.argv[1:])',
                                node, str(path), 'serve', str(self.m.HOME)], check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if link.port_up(self.port): break
            time.sleep(.02)
        self.assertTrue(link.port_up(self.port))
        with patch.multiple(link, NODE=node, GATEWAY=path, BASE=self.root, LIVE=self.m.HOME):
            args = [node, str(path), 'serve', str(self.m.HOME)]
            with patch.object(link, 'LIVE', self.root / 'other'):
                with self.assertRaisesRegex(RuntimeError, str(self.port)):
                    link.launch(args[:-1] + [str(link.LIVE)], self.port)
            process = link.launch(args, self.port)
            try:
                self.assertIsNone(process.poll())
                with self.assertRaisesRegex(RuntimeError, str(self.port)):
                    link.launch(args, self.port)
            finally:
                link.stop(process)

    def test_tunnel_reap_checks_identity_and_full_command(self):
        self.enterContext(patch.object(link, 'SSH', self.root / 'ssh.config'))
        args = link.tunnel_args(ipaddress.IPv4Address('172.18.0.2'))
        command = ' '.join(args)
        identity = f'{os.getuid()} 1 /usr/bin/ssh'
        for who, cmd in [(identity, command + ' extra'),
                         (identity, command.replace(str(link.SSH), '/other')),
                         (identity, command.replace('172.18.0.2', '127.0.0.1')),
                         (identity, command.replace(':3001', ':3002')),
                         (identity, command.replace(':18767', ':18768')),
                         (identity.replace(' 1 ', ' 2 '), command),
                         (f'{os.getuid()+1} 1 ssh', command),
                         ('0 1 node', command)]:
            with patch.object(subprocess, 'check_output', side_effect=['p123', who, cmd]), \
                 patch.object(os, 'kill') as kill, patch.object(link, 'port_up', return_value=True):
                with self.assertRaisesRegex(RuntimeError, '18767'):
                    link.launch(args, 18767)
                kill.assert_not_called()

        with patch.object(subprocess, 'check_output', side_effect=['p123', identity, command]*2), \
             patch.object(os, 'kill') as kill, patch.object(subprocess, 'Popen') as popen, \
             patch.object(link, 'port_up', side_effect=[True, False, False, True]):
            popen.return_value.poll.return_value = None
            self.assertIs(link.launch(args, 18767), popen.return_value)
            kill.assert_called_once_with(123, signal.SIGTERM)

    def test_cleanup_rechecks_before_signalling(self):
        with patch.object(link, 'stale_gateway', side_effect=[123, None]), \
             patch.object(link, 'stale_tunnel', side_effect=[124, 125]), \
             patch.object(os, 'kill') as kill:
            link.reap_leftovers()
            kill.assert_not_called()


class EndingGroup(unittest.TestCase):
    """While the last process of a group ends, macOS answers a signal with "not permitted"."""

    def setUp(self):
        real = os.killpg

        def killpg(group, sig):
            try:
                real(group, sig)
            except OSError:
                pass
            raise PermissionError(1, 'Operation not permitted')
        self.enterContext(patch.object(os, 'killpg', killpg))

    def test_a_finished_step_keeps_its_result(self):
        self.assertEqual(broker.run_group(['/bin/echo', 'done'], '/', {}, 5, lambda: False, True), (0, 'done\n'))
        with self.assertRaises(subprocess.TimeoutExpired):
            broker.run_group(['/bin/sleep', '20'], '/', {}, .2, lambda: False)

    def test_a_slow_query_ends_as_usual(self):
        with self.assertRaisesRegex(RuntimeError, 'unavailable'):
            link._query(['/bin/sleep', '20'], .2, lambda: False)

    def test_a_failed_start_is_cleaned_up(self):
        manager = load_manager(Path(self.enterContext(tempfile.TemporaryDirectory())))
        with (patch.object(manager, 'clear_leftovers') as cleared, patch.object(manager, 'wait_free', return_value={}),
              subprocess.Popen(['/usr/bin/true'], start_new_session=True) as worker):
            self.assertEqual(manager.cleanup_start(worker, 1, 'fixture'), {})
        cleared.assert_called_once_with()
