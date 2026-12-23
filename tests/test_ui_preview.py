"""Smoke-test the normal preview command with synthetic data on loopback."""
from http.client import HTTPConnection
from pathlib import Path
from queue import Queue
import re
import socket
import subprocess
import sys
import threading
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless((ROOT / 'scripts').is_dir(), 'scripts/ is not shipped')
class Preview(unittest.TestCase):
    def test_live_preview(self):
        with subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "scripts" / "ui_preview.py"),
             "--port", "0", "--scenario", "live"],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace",
        ) as server:
            try:
                lines = Queue()
                threading.Thread(target=lambda: lines.put(server.stdout.readline()), daemon=True).start()
                line = lines.get(timeout=15)
                address = re.fullmatch(r"合成预览  http://127\.0\.0\.1:(\d+)/\s*", line)
                self.assertIsNotNone(address, line)
                port = int(address[1])

                if sys.platform == "win32":
                    with socket.socket() as duplicate:
                        duplicate.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        with self.assertRaises(OSError):
                            duplicate.bind(("127.0.0.1", port))

                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request("GET", "/")
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertIn("connect-src 'none'", response.getheader("Content-Security-Policy"))
                    self.assertIn('<script src="/local-view.js">', response.read().decode("utf-8"))

                    conn.request("GET", "/local-view.js")
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertTrue(response.read().startswith(b"window.localView = "))

                    conn.request("GET", "/ui-icon.png")
                    response = conn.getresponse()
                    self.assertEqual((response.status, response.getheader("Content-Type")), (200, "image/png"))
                    response.read()

                    conn.request("GET", "/ws-state")
                    response = conn.getresponse()
                    self.assertEqual(response.status, 404)
                    response.read()
                finally:
                    conn.close()
                second = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / "scripts" / "ui_preview.py"), str(port)],
                                        capture_output=True, encoding="utf-8", timeout=15)
                self.assertEqual((second.returncode, second.stdout), (1, ""))
                self.assertEqual(second.stderr.strip(), f"端口 {port} 用不了，可能已被占用。请用 --port 换一个。")
            finally:
                server.terminate()
                server.wait(timeout=5)
