"""Serve the workbench inside the AppContainer. The supervisor accepts the browsers and keeps their sockets."""
from queue import Empty, Queue
import threading
import time

from luo.loopback import ThreadingHTTPServer


class BrowserServer(ThreadingHTTPServer):
    def __init__(self, broker, port, handler):
        super().__init__(('127.0.0.1', port), handler, bind_and_activate=False)
        self.socket.close()
        self.server_name, self.server_port = self.server_address
        self.broker = broker
        self.arrived = Queue(1)
        self.stop, self.idle, self.closed = (threading.Event() for _ in range(3))
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while not self.closed.is_set():
            try:
                self.arrived.put(self.broker.accept('workbench'))
            except OSError:
                time.sleep(.15)

    def get_request(self):
        try:
            return self.arrived.get(timeout=self.pause)
        except Empty:
            raise TimeoutError from None

    def serve_forever(self, poll_interval=.5):
        self.pause = poll_interval
        self.idle.clear()
        try:
            while not self.stop.is_set():
                self._handle_request_noblock()
        finally:
            self.stop.clear()
            self.idle.set()

    def shutdown(self):
        self.stop.set()
        self.idle.wait()

    def server_close(self):
        super().server_close()
        self.closed.set()
        while not self.arrived.empty():
            self.arrived.get()[0].close()
