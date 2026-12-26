"""Packaging checks run from the CI checkout, where the build files exist."""
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from docker.console_proxy import Facade, serve
from docker.supervisor import _env_port

ROOT = Path(__file__).resolve().parents[2]


def healthcheck_command():
    dockerfile = (ROOT / 'Dockerfile').read_text(encoding='utf8')
    match = re.search(r'HEALTHCHECK[^\n]*\\\n\s*CMD\s+(\[[^\n]+\])', dockerfile)
    if not match:
        raise AssertionError('Dockerfile HEALTHCHECK must use JSON exec form')
    return json.loads(match.group(1))


class TestDockerPackaging(unittest.TestCase):
    def test_healthcheck_matches_facade_readiness(self):
        cmd = healthcheck_command()
        self.assertEqual(cmd[:3], ['python3', '-B', '-c'])
        facade = Facade('tok', 1, 'docker-uid')
        server = serve(facade, 0, 'sec')
        try:
            env = dict(os.environ, DAFEIYU_PORT=str(server.server_port))
            cmd = [sys.executable, *cmd[1:]]
            ok = subprocess.run(cmd, env=env, capture_output=True, timeout=5, cwd=ROOT)
            self.assertEqual(ok.returncode, 0, ok.stderr.decode('utf8', 'replace'))
            facade.set_worker('', False)
            down = subprocess.run(cmd, env=env, capture_output=True, timeout=5, cwd=ROOT)
            self.assertNotEqual(down.returncode, 0)
        finally:
            server.shutdown()
            server.server_close()

    def test_healthcheck_uses_supervisor_port_rules(self):
        cmd = healthcheck_command()
        self.assertEqual(cmd[:3], ['python3', '-B', '-c'])
        for raw in ('', '0', '65536', 'bad', '999999999999999999999999999',
                    '18766', '018766', ' +18766 ', '18_766', '１８７６６'):
            with self.subTest(raw=raw), patch.dict(os.environ, {'DAFEIYU_PORT': raw}):
                conn = Mock()
                conn.getresponse.return_value.status = 200
                with patch('http.client.HTTPConnection', return_value=conn) as connect:
                    with self.assertRaises(SystemExit) as result:
                        exec(cmd[3], {})
                    self.assertEqual(result.exception.code, 0)
                self.assertEqual(connect.call_args.args[:2],
                                 ('127.0.0.1', _env_port('DAFEIYU_PORT', 18765)))

    def test_compose_and_workflow_invariants(self):
        compose = (ROOT / 'docker-compose.yml').read_text(encoding='utf8')
        grace = int(re.search(r'stop_grace_period: (\d+)s', compose)[1])
        supervisor = (ROOT / 'docker/supervisor.py').read_text(encoding='utf8')
        worker = int(re.search(r'def stop_worker\(proc, grace=(\d+)\)', supervisor)[1])
        self.assertGreater(grace, worker + 5)  # Docker must not kill it before the worker's own stop is over.
        self.assertIn('max-size: "10m"', compose)
        self.assertNotIn('DAFEIYU_PORT:', compose)
        self.assertIn('"127.0.0.1:18765:18765"', compose)
        self.assertNotIn('healthcheck:', compose)

        workflow = (ROOT / '.github/workflows/docker.yml').read_text(encoding='utf8')
        self.assertNotIn('docker/setup-buildx-action@', workflow)
        self.assertNotIn('docker/build-push-action@', workflow)
        self.assertNotIn('type=gha', workflow)
        self.assertIn('docker build -t dafeiyu:local .', workflow)
        self.assertIn('python3 -B -m unittest docker.tests.check_packaging -v', workflow)


if __name__ == '__main__':
    unittest.main()
