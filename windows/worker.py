"""Isolated entry point for the installed Windows workbench."""
from functools import partial
import json
from pathlib import Path
import sys
import threading
import time
from zoneinfo import reset_tzpath


def main():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from platforms import native
    from platforms.base import atomic_write
    from windows.browser import BrowserServer
    from windows.gateway import Link
    from windows.socket_broker import SocketClient, _read

    if not native.fenced():
        raise PermissionError('AppContainer is required')
    native.private_folders()
    home = Path.cwd()
    native.set_sandbox_roots(root, home)
    requests, responses = sys.stdout.buffer, sys.stdin.buffer
    sys.stdout = sys.stderr
    size = int.from_bytes(_read(responses, 4), 'big')
    if not 0 < size <= 73728:
        raise ValueError('invalid startup configuration')
    # A later release may send more when it goes back to this one.
    binding, credentials, routes, port, *extra = json.loads(_read(responses, size))
    reset_tzpath([str(root / 'runtime' / 'tzdb')])
    from zoneinfo import ZoneInfo
    ZoneInfo('Asia/Shanghai')
    from luo import liveconfig, studio

    binding = liveconfig.with_own_model(binding)
    client = SocketClient(requests, responses)
    features = extra[0] if extra else []
    if 'first' in features or 'model' in features:
        from windows.first_run import Setup
        client.setup = Setup(client, pending='model' in features)
    if 'updates' in features:
        from windows.updater import Updates
        client.updates = Updates(client)
    if 'workshop' in features:
        client.workshop_channel = lambda action='tool': client.connect('workshop', action)
        if 'patches' in features:
            from windows.workshop_client import PatchClient
            client.patch_service = PatchClient(client)
    client.sheets = 'sheets' in features
    client.bili_text = 'bili-text' in features
    client.video_budget = 'video-budget' in features
    native.set_network_broker(client)
    native.enable_image_tools((root / 'runtime' / 'media' / 'decode.exe').is_file() and binding['enabled'])
    gateway_link = (Link(client.connector('model', tuple(routes['model'])), credentials['gateway'])
                    if 'gateway' in credentials else None)

    class Runtime:
        qq = staticmethod(client.connector('qq', tuple(routes.get('qq', ()))))
        model = staticmethod(client.connector('model', tuple(routes.get('model', ()))))

        gateway = gateway_link
        phones = client if routes else None
        choose = staticmethod(client.choose)

        @staticmethod
        def secret(_directory, reference):
            if reference is None:
                return ''
            name = {'model.secret': 'model', 'snowluma.secret': 'qq', 'gateway.secret': 'gateway'}[reference]
            return credentials[name]

    if 'first' not in features:
        atomic_write(native, home / 'live.json', json.dumps(binding, ensure_ascii=False).encode('utf-8'))
    elif (home / 'live.json').exists():
        # Older workers wrote a disabled placeholder even on a fresh install.
        from luo.chats import _read
        with native.directory(home) as fd:
            if _read(fd, 'live.json', 65536) != {'enabled': False}:
                raise ValueError('orphaned worker configuration')
            native.unlink('live.json', parent=fd)
    with studio.start(home, 0, listener=partial(BrowserServer, client, port), native_runtime=Runtime()) as server:
        def monitor():
            while True:
                time.sleep(.2)
                try:
                    if not client.stopping():
                        continue
                except OSError:
                    pass
                break
            server.shutdown()

        threading.Thread(target=monitor, daemon=True).start()
        try:
            server.serve_forever(poll_interval=.2)
        finally:
            server.studio.shutdown()


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        import traceback

        # Source text, exceptions from providers and command arguments can contain
        # user data. Log only the exception class and installed code locations.
        locations = ' > '.join(f'{Path(frame.filename).name}:{frame.lineno}'
                               for frame in traceback.extract_tb(error.__traceback__))
        cause = error.__cause__ or error
        sys.stderr.write(f'{type(error).__name__} ({type(cause).__name__}, '
                         f'winerror={getattr(cause, "winerror", None)}): {locations}\n')
        raise SystemExit(1) from None
