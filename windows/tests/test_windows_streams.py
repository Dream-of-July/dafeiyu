"""The connections the supervisor hands to the sandbox. They need nothing from Windows itself."""
import socket
import sys
import threading
import time
import unittest

from test_recovery import fill
from windows.relay import Relays
from windows.socket_broker import LocalSocket


class Streams(unittest.TestCase):
    def setUp(self):
        self.ends = []
        if sys.platform == 'win32':
            relays = Relays()
            self.addCleanup(relays.close)
            pair = relays.pair()
        else:
            pair = socket.socketpair()
        for end in pair:
            stream = LocalSocket(end.family, end.type, end.proto, fileno=end.detach())
            stream.settimeout(5)
            self.addCleanup(stream.close)
            self.ends.append(stream)

    def woken(self, action, stream):
        began = time.monotonic()
        threading.Timer(.2, stream.shutdown, (socket.SHUT_RDWR,)).start()
        try:
            return action()
        finally:
            self.assertLess(time.monotonic()-began, 2)

    def test_a_shutdown_wakes_a_read_and_a_write_even_through_a_copy(self):
        near, far = self.ends
        copy = near.dup()
        self.addCleanup(copy.close)
        copy.settimeout(5)
        fill(copy, far)
        with self.assertRaises(OSError) as raised:
            self.woken(lambda: copy.sendall(bytes(32 << 20)), near)
        self.assertNotIsInstance(raised.exception, TimeoutError)

    def test_a_shutdown_ends_a_quiet_read(self):
        near, _ = self.ends
        self.assertEqual(self.woken(lambda: near.recv(9), near), b'')

    def test_whole_data_and_the_time_limit_stay(self):
        near, far = self.ends
        data, got = bytes(range(256)) * 9000, bytearray()

        def read():
            while len(got) < len(data):
                got.extend(far.recv(65536))
        thread = threading.Thread(target=read, daemon=True)
        thread.start()
        near.sendall(data)
        thread.join(5)
        self.assertEqual(bytes(got), data)
        near.settimeout(.2)
        with self.assertRaises(TimeoutError):
            near.recv(1)
        fill(near, far)
        with self.assertRaises(TimeoutError):
            near.sendall(bytes(32 << 20))
        near.settimeout(0)
        with self.assertRaises(BlockingIOError):
            near.recv(1)


if __name__ == '__main__':
    unittest.main()
