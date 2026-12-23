"""Send a sandbox only sockets for routes chosen by its supervisor."""
import socket
import threading


_ROUTES = {'qq': b'Q', 'model': b'M', 'workbench': b'W'}
_MAX_SHARE = 4096


def open_workbench(port):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(('127.0.0.1', port))
        listener.listen()
    except OSError:
        listener.close()
        raise
    return listener


def _read(stream, count):
    data = stream.read(count)
    if len(data) != count:
        raise ConnectionError('the supervisor channel closed')
    return data


class SocketClient:
    def __init__(self, requests, responses):
        self.requests = requests
        self.responses = responses
        self.lock = threading.Lock()

    def connect(self, route):
        with self.lock:
            self.requests.write(_ROUTES[route])
            self.requests.flush()
            size = int.from_bytes(_read(self.responses, 2), 'big')
            if not size:
                raise ConnectionError('the supervisor refused the route')
            if size > _MAX_SHARE:
                raise ConnectionError('invalid supervisor socket')
            payload = _read(self.responses, size)
            connection = None
            try:
                connection = socket.fromshare(payload)
                connection.set_inheritable(False)
                self.requests.write(b'+')
                self.requests.flush()
                return connection
            except OSError:
                if connection is not None:
                    connection.close()
                self.requests.write(b'-')
                self.requests.flush()
                raise

    def connector(self, route):
        """Adapt one fixed route for http.client or the OneBot client."""
        def dial(_address, timeout=None, source_address=None):
            if source_address is not None:
                raise ValueError('the supervisor owns the socket source address')
            connection = self.connect(route)
            try:
                connection.settimeout(timeout)
                return connection
            except OSError:
                connection.close()
                raise
        return dial


def serve_sockets(requests, responses, pid, routes, *, listener=None):
    """The route table and target PID are fixed by the host, never sent by the child."""
    addresses = {_ROUTES[name]: address for name, address in routes.items()}
    workbench = _ROUTES['workbench']
    if workbench in addresses or (listener is not None and (
        listener.family != socket.AF_INET or listener.getsockname()[0] != '127.0.0.1'
        or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
    )):
        raise ValueError('the workbench requires a prebound IPv4 loopback listener')
    while (route := requests.read(1)):
        address = addresses.get(route)
        connection = None
        if route == workbench:
            connection, listener = listener, None
        elif address is not None:
            try:
                connection = socket.create_connection(address, timeout=5)
            except OSError:
                pass
        if connection is None:
            responses.write(b'\0\0')
            responses.flush()
            continue
        with connection:
            payload = connection.share(pid)
            if not 0 < len(payload) <= _MAX_SHARE:
                raise ConnectionError('invalid supervisor socket')
            responses.write(len(payload).to_bytes(2, 'big') + payload)
            responses.flush()
            # Retain the original socket until the child imports the duplicate.
            if _read(requests, 1) not in (b'+', b'-'):
                raise ConnectionError('invalid supervisor acknowledgment')
