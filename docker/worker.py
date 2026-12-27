"""Workbench process (UID dafeiyu): unmodified studio behind the internal secret.

The supervisor passes a 256-bit secret, the internal loopback port, the staged
0700 gateway dir, and the broker/media client FDs over the stdin pipe — never
the environment, never the disk. ``studio.Handler`` is wrapped BEFORE
``studio.start()`` so even the early startup ``/health`` thread enforces a
constant-time ``X-Dafeiyu-Internal`` check.
"""
import hmac
import json
import signal
import socket
import struct
import sys
from pathlib import Path


def _read_exact(stream, count):
    data = bytearray()
    while len(data) < count:
        chunk = stream.read(count - len(data))
        if not chunk:
            raise OSError('startup packet truncated')
        data.extend(chunk)
    return bytes(data)


class MediaClient:
    """Per-request SCM_RIGHTS socketpair client matching ``docker.broker.MediaServer``."""

    def __init__(self, fd):
        self.control = socket.socket(fileno=int(fd))
        self.control.set_inheritable(False)

    def decode(self, operation, data, seconds):
        from docker.media_helper import OP_CODES
        if operation not in OP_CODES or not 24 <= len(data) <= 48 * 1024 * 1024:
            return b''
        payload = bytes([OP_CODES[operation] | 128, max(1, min(20, int(seconds)))]) + bytes(data)
        client, server = socket.socketpair()
        try:
            with server:
                socket.send_fds(self.control, [b'M'], [server.fileno()])
            client.settimeout(max(1, min(int(seconds) + 10, 30)))
            client.sendall(struct.pack('!I', len(payload)) + payload)
            size = struct.unpack('!I', self._exact(client, 4))[0]
            if size > 16 * 1024 * 1024:
                return b''
            return self._exact(client, size)
        except (OSError, struct.error):
            return b''
        finally:
            client.close()

    def _exact(self, sock, count):
        data = bytearray()
        while len(data) < count:
            chunk = sock.recv(count - len(data))
            if not chunk:
                raise OSError('media channel closed')
            data.extend(chunk)
        return bytes(data)


def main():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    requests = sys.stdin.buffer
    size = struct.unpack('!I', _read_exact(requests, 4))[0]
    if not 0 < size <= 65536:
        raise ValueError('invalid startup packet')
    packet = json.loads(_read_exact(requests, size))
    sys.stdout = sys.stderr

    from platforms import linux as native

    home = Path(packet['home'])
    internal_port = int(packet['internal_port'])
    phone_port = int(packet.get('phone_port') or 18768)
    tier = packet.get('tier') or 'docker-uid'
    secret = packet['internal_secret']
    gateway_dir = packet.get('gateway_dir')

    media_fd = packet.get('media_fd')
    media = MediaClient(media_fd) if media_fd is not None else None
    native.set_fenced(tier != 'docker-single-user')
    if media is not None:
        native.set_media_decoder(media.decode)

    advertise = packet.get('advertise')  # [ip, prefix] in bridge mode
    phone_mode = packet.get('phone_mode') or 'host'

    # No default Phones listener may bind before DockerPhones is installed.
    native.set_network_provider(lambda: None)

    if gateway_dir:
        from luo import macos_link
        macos_link.GATEWAY = Path(gateway_dir) / 'plan.mjs'

    from platforms import capabilities
    capabilities.activate_docker(packet.get('setup_port'), tier != 'docker-single-user',
                                 packet.get('files', False), workshop=packet.get('workshop', False),
                                 self_update=packet.get('self_update', False))
    from luo import studio

    studio.Studio.edition = ('Docker', [])

    # Guard the server class passed to ThreadingHTTPServer BEFORE studio.start()
    # so even the early startup /health thread requires X-Dafeiyu-Internal, while
    # leaving studio.Handler untouched for PhoneHandler (which subclasses it).
    base_handler = studio.Handler

    class Guarded(base_handler):
        def _internal_ok(self):
            given = self.headers.get('X-Dafeiyu-Internal', '')
            return hmac.compare_digest(given.encode(), secret.encode())

        def do_GET(self):
            if not self._internal_ok():
                return self.send(b'forbidden', 'text/plain', 403)
            return super().do_GET()

        def do_POST(self):
            if not self._internal_ok():
                return self.send(b'forbidden', 'text/plain', 403)
            return super().do_POST()

    orig_server_cls = studio.ThreadingHTTPServer

    def _guarded_server(address, _handler):
        return orig_server_cls(address, Guarded)

    studio.ThreadingHTTPServer = _guarded_server
    try:
        srv = studio.start(home, internal_port)
    finally:
        studio.ThreadingHTTPServer = orig_server_cls

    with srv:
        phones = getattr(srv.studio, 'phones', None)
        if phones is not None:
            try:
                phones.close()
            except Exception:
                pass
            srv.studio.phones = None

        from docker.phone_worker import DockerPhones, bridge_observed
        if phone_mode == 'bridge' and advertise:
            ip, prefix = advertise
            observed = lambda: bridge_observed(ip, int(prefix))  # noqa: E731
            docker_phones = DockerPhones(home, phone_port,
                                         advertise=(ip, phone_port), observed=observed)
            native.set_network_provider(observed)
        elif phone_mode == 'bridge':
            docker_phones = DockerPhones(home, phone_port, observed=lambda: None)
            native.set_network_provider(lambda: None)
        else:
            native.set_network_provider(None)
            docker_phones = DockerPhones(home, phone_port)
        srv.studio.phones = docker_phones
        try:
            docker_phones.start(srv.studio)
        except Exception as error:
            sys.stderr.write(f'dafeiyu: phone pairing unavailable: {type(error).__name__}\n')

        signal.signal(signal.SIGTERM, signal.default_int_handler)
        try:
            srv.serve_forever(poll_interval=.2)
        except KeyboardInterrupt:
            pass
        finally:
            srv.studio.shutdown()


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        import traceback
        locations = ' > '.join(f'{Path(frame.filename).name}:{frame.lineno}'
                               for frame in traceback.extract_tb(error.__traceback__))
        sys.stderr.write(f'{type(error).__name__}: {locations}\n')
        raise SystemExit(1) from None
