"""Run the shared pairing and HTTP handlers inside the workbench AppContainer."""
from contextlib import suppress
import socket
import socketserver
import threading

from luo.phones import PhoneHandler, Phones, _Listener
from .phone import PORT


_PROBLEMS = {'public': '请先在 Windows 设置中将此 Wi-Fi 设为专用网络', 'unknown': '无法识别当前 Wi-Fi，请稍后重试'}


class WindowsPhones(Phones):
    desktop = 'Windows'
    poll = 30  # Every look starts a PowerShell. The supervisor's lease covers three.
    problem = ''
    reached = False

    def __init__(self, home, broker):
        super().__init__(home, PORT)
        self.broker = broker

    def _look(self, epoch):
        try:
            networks = self.broker.phone('look')
            if self.stop.is_set() or epoch != self.epoch:
                return None
            row = min(networks, key=lambda row: self._rank(row[0], row[2]), default=None)
        except (OSError, TypeError, ValueError):
            self.problem = 'unknown'
            listener = self.listener
            # The network did not change just because Windows was slow. The lease decides.
            return listener.network if listener is not None else None
        self.problem = ''
        if row is not None:
            return tuple(row)
        with suppress(OSError, ValueError):
            self.problem = 'public' if self.broker.phone('public') is True else ''
        return None

    def _apply(self, observed):
        if self.listener is not None and self.listener.network != observed:
            self._disconnect()
        if self.listener is not None:
            try:
                # The supervisor closes the port when its lease ends, for example while the PC sleeps.
                self.broker.phone('open', observed)
            except (OSError, ValueError):
                self._disconnect()
                if self.problem == 'unknown':
                    observed = None
        super()._apply(observed)
        if self.state == 'offline' and self.problem:
            self._publish(self.problem)

    def _absent(self):
        return _PROBLEMS.get(self.problem) or super()._absent()

    def _mac_state(self):
        # Windows does not say whether its firewall lets phones in. A connection does.
        return dict(super()._mac_state(), reached=self.reached)

    def _listen(self, ip, prefix, identity):
        return BrokerListener((ip, prefix, identity), self)


class BrokerListener(_Listener):
    def __init__(self, network, phones):
        self.network = network
        address = network[0], PORT
        socketserver.BaseServer.__init__(self, address, PhoneHandler)
        self._configure(address, phones, network[1])
        self.host = f'{address[0]}:{address[1]}'
        self.closed = threading.Event()
        self.broker = phones.broker
        self.broker.phone('open', network)

    def serve_forever(self, _interval):
        while not self.closed.is_set():
            try:
                peer = self.broker.connect('phone')
            except OSError:
                self.closed.wait(.15)
                continue
            try:
                address = peer.getpeername()
            except OSError:
                peer.close()
                continue
            if address[0] != self.network[0]:  # The PC opening its own address does not pass the firewall.
                self.phones.reached = True
            if self.closed.is_set() or not self.verify_request(peer, address):
                peer.close()
                continue
            try:
                self.process_request(peer, address)
            except (OSError, RuntimeError):
                self.shutdown_request(peer)

    def server_close(self):
        self.closed.set()
        with suppress(OSError):
            self.broker.phone('close')
        with self.gate:
            for peer in self.clients:
                with suppress(OSError):
                    peer.shutdown(socket.SHUT_RDWR)

    def close(self):
        self.server_close()
        self.worker.join(.5)
