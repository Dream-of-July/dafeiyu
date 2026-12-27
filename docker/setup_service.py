"""First binding, run by the supervisor under the owner of data-live."""
import json
from pathlib import Path
import secrets
import sys

DEFAULT_BRIDGE = '.setup-host-bridge'


def apply(home, port, default_bridge, request):
    from luo import liveconfig, onboarding
    from platforms import macos, native
    from docker.setup import subscription_files

    def check(ok):
        if not ok:
            raise ValueError

    with liveconfig._directory(home) as (fd, _):
        native.lock_exclusive(fd)
        check(native.private_directory(home, handle=fd))
        draft, stamp = onboarding._draft(fd)
        check(stamp and onboarding._address(draft['url'], draft['token'])[0] == port)

        def guard(*, check_draft=True):
            check(onboarding._stamp(fd, 'live.json') is None)
            if check_draft:
                check(onboarding._stamp(fd, 'setup.json') == stamp)
            else:
                check(onboarding._draft(fd)[0] == onboarding._MODEL)

        guard()
        if request == {'probe': port}:
            return
        check(request.keys() == {'stamp', 'binding'} and request['stamp'] == list(stamp))
        doc = request['binding']
        check(doc['url'] == draft['url'] and doc['enabled'] is True and doc['send'] is True
              and doc['old_sender_stopped'] is True)
        check(doc['provider'] == dict(lane='local', base=onboarding._GATEWAY, consent=True,
                                      model=liveconfig.MODELS['terra'], key={'file': 'model.secret'}))
        key, access = liveconfig._validate(doc)
        check(key == 'model.secret' and access == ('snowluma.secret' if draft['token'] else None))
        files = {'model.secret': secrets.token_urlsafe(32).encode()}
        if access:
            files[access] = draft['token'].encode('ascii')
        if default_bridge:
            files[DEFAULT_BRIDGE] = b'1'
        files['setup.json'] = json.dumps(onboarding._MODEL).encode()
        files['live.json'] = json.dumps(doc, ensure_ascii=False).encode()
        # Same exclusive live.json publication and rollback as the POSIX Mac setup.
        macos.Setup().publish(home, fd, subscription_files(home, files), guard)


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        apply(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3] == '1', json.load(sys.stdin))
    except Exception:
        sys.exit(1)
