"""Seatbelt policies shared by the supervisor and standalone workshop."""
from contextlib import ExitStack
import ctypes
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time

EXEC = '/usr/bin/sandbox-exec'
PATH = '/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin'
HOST_PORTS = (18765, 18766, 18767, 18768)
CERTIFICATES = ('/opt/homebrew/etc/ca-certificates/cert.pem', '/usr/local/etc/ca-certificates/cert.pem',
                '/private/etc/ssl/cert.pem')
PROTECTED = ('.git', '.runtime', 'published', 'active.json', 'incidents.jsonl', 'prompt_overlay.md')

_BIN = ('/usr', '/bin', '/sbin', '/opt/homebrew', '/Library/Developer',
        '/Library/Frameworks/Python.framework', '/Applications/Xcode.app')
_READ = _BIN + ('/System', '/dev/fd', '/private/etc', '/private/var/db/timezone',
                '/private/var/db/dyld', '/private/var/select')
# Homebrew's OpenSSL stops a program at once when it may not read its own openssl.cnf.
_ETC = ('/opt/homebrew/etc', '/usr/local/etc')
_TLS = tuple(f'{etc}/{part}' for etc in _ETC for part in ('ca-certificates', 'openssl@3/certs', 'openssl@4/certs'))
_TLS_FILES = tuple(f'{etc}/openssl@{n}/{part}' for etc in _ETC for n in (3, 4) for part in ('cert.pem', 'openssl.cnf'))
# Never all of /dev: the owner's open terminals live there.
_DEV = ('/dev/null', '/dev/zero', '/dev/random', '/dev/urandom', '/dev/dtracehelper')
_MACH = ('system.opendirectoryd.libinfo', 'system.notification_center', 'system.logger', 'logd',
         'SystemConfiguration.configd', 'SystemConfiguration.DNSConfiguration',
         'trustd', 'trustd.agent', 'dnssd.service', 'networkd')
# Never kern.proc*: that is the table of every running program.
_SYSCTL = ('kern.osproductversion', 'kern.osproductversioncompat', 'kern.osversion', 'kern.osrelease',
           'kern.ostype', 'kern.version', 'kern.hostname', 'kern.argmax', 'kern.ngroups',
           'kern.maxfilesperproc', 'kern.usrstack64', 'kern.osvariant_status', 'kern.secure_kernel',
           'kern.willshutdown', 'kern.bootargs', 'sysctl.proc_native', 'sysctl.proc_translated',
           'kern.boottime', 'kern.sysv.semmns', 'sysctl.name2oid', 'vm.loadavg', 'vm.pagesize', 'security.mac.lockdown_mode_state')


def quote(path):
    path = os.fspath(path)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        raise ValueError('invalid sandbox path')
    return json.dumps(path, ensure_ascii=False)


def _paths(paths, kind='subpath'):
    return ''.join(f'({kind} {quote(p)})' for p in paths)


def env(home, tmp, **more):
    found = dict(DEVELOPER_DIR='/Library/Developer/CommandLineTools')      # python3 and git by name
    # python.org's Python has no certificates of its own until its user runs a second installer.
    for bundle in CERTIFICATES:
        if os.path.exists(bundle):
            found.update(CURL_CA_BUNDLE=bundle, SSL_CERT_FILE=bundle)
            break
    return dict(PATH=PATH, HOME=str(home), TMPDIR=str(tmp), LANG='en_US.UTF-8',
                **{k: v for k, v in found.items() if os.path.exists(v)}, **more)


def new_mark():
    return 'aluo.fence.' + secrets.token_hex(16)


def _base(read=(), write=(), marks=(), *, node=None):
    # Only name what is allowed. A later "deny" of single ports, and process-info
    # with (target same-sandbox), both let some requests through on this macOS.
    return f'''(version 1)
(deny default)
(allow process-fork)
(allow process-exec* {_paths(_BIN)})
(allow signal (target same-sandbox))
(deny process-info*)
(allow process-info* (target self))
(allow sysctl-read (sysctl-name-prefix "hw.")(sysctl-name-prefix "machdep.cpu.")
    (sysctl-name {' '.join(map(quote, _SYSCTL))}))
(allow file-read-metadata)
(allow system-socket)
(allow ipc-posix-shm-read-data (ipc-posix-name "apple.shm.notification_center"))
(allow ipc-posix-sem* (ipc-posix-name-prefix "/mp-"))
(allow file-read* (literal "/")(literal "/Library/Preferences/Logging/com.apple.diagnosticd.filter.plist"){_paths(_DEV, 'literal')}{_paths(_READ + read + write)})
{_node(node)}(deny file-read* process-exec* (subpath "/opt/homebrew/var")(subpath "/opt/homebrew/etc")
    (subpath "/usr/local/var")(subpath "/usr/local/etc"))
(allow file-read* {_paths(_TLS)}{_paths(_TLS_FILES, 'literal')})
(allow file-write* {_paths(write)}(literal "/dev/null")(literal "/dev/dtracehelper"))
(allow mach-lookup {_paths(('com.apple.' + name for name in _MACH), 'global-name')}{_paths(marks, 'global-name')})
''' + (f'(deny file-write* {_paths(write, "literal")})\n' if write else '')


def valid_ports(ports):
    return (isinstance(ports, (list, tuple)) and len(ports) <= 8
            and all(type(p) is int and 1024 <= p <= 65535 and p not in HOST_PORTS for p in ports))


def _web(ports=()):
    extra = ''.join(f'(remote tcp "localhost:{p}")' for p in ports)
    return ('(allow network-outbound (literal "/private/var/run/mDNSResponder")'
            f'(remote tcp "*:443")(remote tcp "*:80"){extra})\n')


_DECODER = '(allow mach-lookup (global-name "com.apple.coremedia.videodecoder"))\n'
_GRAPHICS = '(allow iokit-open-user-client (iokit-user-client-class "IOSurfaceRootUserClient" "AGXDeviceUserClient"))\n'


def _node(node):
    if not node:
        return ''
    binary = Path(node).resolve(strict=True)
    if not binary.is_file():
        raise ValueError('invalid node path')
    return f'(allow file-read* process-exec* (literal {quote(binary)}))\n'


def app_profile(root, release, ports=(), port=18765, marks=(), *, node=None, binding=()):
    if not valid_ports(ports) or type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError('invalid ports')
    if len(binding) > 2 or any(type(p) is not int or not 1 <= p <= 65535 or p in HOST_PORTS for p in binding):
        raise ValueError('invalid binding ports')
    root = Path(root).resolve()
    return (_base((Path(release).resolve(),), (root / 'data-live', root / 'run/tmp'), marks, node=node)
            + _GRAPHICS + _DECODER + _web((18766, 18767, *ports, *binding)) + f'''
(allow network-bind (local tcp "localhost:{port}")(local tcp "localhost:18766")(local tcp "*:18768"))
(allow network-inbound (local tcp "*:{port}")(local tcp "*:18766")(local tcp "*:18768"))
''')


def tool_profile(workshop, marks=()):
    # Anchor the grant at the trusted parent. Never resolve a replaceable
    # workshop or any protected entry into a grant for its symlink target.
    path = Path(workshop)
    workspace = path.parent.resolve() / path.name
    if workspace.is_symlink():
        raise ValueError('workshop is a link')
    return (_base(write=(workspace,), marks=marks) + _web()
            + f'(deny file-write* {_paths(workspace / name for name in PROTECTED)})\n')


def free_ports(count=96):
    """Loopback ports nobody uses right now. A test run may use these and no other."""
    with ExitStack() as stack:
        held = [stack.enter_context(socket.create_server(('127.0.0.1', 0))) for _ in range(count)]
        return sorted({s.getsockname()[1] for s in held} - set(HOST_PORTS))


# Port 0 would give a test a port its sandbox does not name. Hand out one it does.
_PYTHON_PORTS = """
import errno, os, random, socket, sys
_ports = [int(p) for p in os.environ.get('ALUO_TEST_PORTS', '').split()]
_bind = socket.socket.bind
def bind(self, address):
    if self.family not in (socket.AF_INET, socket.AF_INET6) or not _ports or address[1] != 0:
        return _bind(self, address)
    for port in random.sample(_ports, len(_ports)):
        try:
            return _bind(self, (address[0], port, *address[2:]))
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
    raise OSError(errno.EADDRNOTAVAIL, 'no free test port')
socket.socket.bind = bind
# Homebrew has its own module of this name. Let it run as well.
sys.path[:] = [p for p in sys.path if os.path.realpath(p or '.') != os.path.dirname(os.path.realpath(__file__))]
_this = sys.modules.pop('sitecustomize')
try:
    import sitecustomize
except ImportError:
    sys.modules['sitecustomize'] = _this
"""
_NODE_PORTS = """
const net = require('net'), fs = require('fs'), path = require('path');
const ports = (process.env.ALUO_TEST_PORTS || '').split(' ').filter(Boolean).map(Number);
const listen = net.Server.prototype.listen;
const claim = () => {
  for (const port of ports) try { fs.mkdirSync(path.join(__dirname, 'used-' + port)); return port; } catch {}
  throw new Error('no free test port');
};
net.Server.prototype.listen = function (first, ...rest) {
  if (ports.length && first === 0) first = claim();
  else if (ports.length && first && typeof first === 'object' && first.port === 0) first = {...first, port: claim()};
  return listen.call(this, first, ...rest);
};
"""


def port_helpers(folder, ports):
    """Environment that makes port 0 work inside the test sandbox."""
    folder = Path(folder)
    folder.mkdir(mode=0o700)
    (folder / 'sitecustomize.py').write_text(_PYTHON_PORTS, encoding='utf8')
    (folder / 'ports.cjs').write_text(_NODE_PORTS, encoding='utf8')
    return dict(ALUO_TEST_PORTS=' '.join(map(str, ports)), PYTHONPATH=str(folder),
                NODE_OPTIONS='--require=' + json.dumps(str(folder / 'ports.cjs')))


def test_profile(tree, scratch, ports=(), marks=(), *, node=None):
    names = ''.join(f'(remote tcp "localhost:{p}")' for p in ports if p not in HOST_PORTS)
    network = '' if not names else (
        f'(allow network-bind network-inbound {names.replace("remote", "local")})\n'
        f'(allow network-outbound {names})\n')
    return _base(write=(Path(tree).resolve(), Path(scratch).resolve()), marks=marks, node=node) + _GRAPHICS + _DECODER + network


def _marked(lib, pid, mark):
    def may(name):  # 2: a mach service name, 0x40000000: do not log
        return lib.sandbox_check(pid, b'mach-lookup', 2 | 0x40000000, ctypes.c_char_p(name.encode())) == 0
    # An open process may enter another sandbox between two questions. Without the last
    # one it would pass for ours, and whoever asked would kill a program just starting.
    return may(mark) and not may('aluo.fence.none') and may(mark)


def sweep(mark):
    """Kill everything started under a profile with this mark, also what left its process group.

    The mark is a service name only that profile allows, so no program of the owner can match."""
    lib = ctypes.CDLL('/usr/lib/libsandbox.1.dylib')
    lib.sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    libproc = _load_libproc()
    for _ in range(200):
        pids = (ctypes.c_int * 16384)()
        count = libproc.proc_listallpids(pids, ctypes.sizeof(pids)) if libproc else 0
        found = [p for p in pids[:max(0, count)] if p > 1 and p != os.getpid() and _marked(lib, p, mark)]
        if not found:
            return True
        for pid in found:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(.02)
    return False


def check():
    try:
        return subprocess.run([EXEC, '-p', _base(), '/usr/bin/true'], timeout=5,
                              env={'PATH': PATH}, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# --- memory watchdog -------------------------------------------------------
# RLIMIT_AS / RLIMIT_DATA cannot be lowered on Apple silicon, so the host
# polls the physical footprint of the sandboxed process group instead.

_libproc = None


def _load_libproc():
    global _libproc
    if _libproc is None:
        try:
            _libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        except OSError:
            _libproc = False
    return _libproc


def _group_footprint(pgid: int) -> int:
    """Physical footprint in bytes of every process in the group (0 if unknown)."""
    libproc = _load_libproc()
    if not libproc:
        return 0
    try:
        pids = (ctypes.c_int * 256)()
        filled = libproc.proc_listpgrppids(pgid, pids, ctypes.sizeof(pids))
        count = max(0, min(256, filled))  # returns the number of pids written
        members = [pids[i] for i in range(count) if pids[i] > 0] or [pgid]
        total = 0
        for pid in members:
            info = (ctypes.c_uint64 * 64)()  # rusage_info_v2 is far smaller
            if libproc.proc_pid_rusage(pid, 2, ctypes.byref(info)) == 0:
                total += int(info[9])  # ri_phys_footprint
        return total
    except Exception:
        return 0


def file_profile(source, scratch, converter, marks=()):
    """Private snapshot, one scratch directory, no network or general executable grant."""
    tools = ('/usr/bin/osascript', '/usr/bin/textutil')
    libraries = ('/System/Library', '/usr/lib', '/usr/share/icu', '/private/var/db/dyld',
                 '/private/var/db/timezone', Path(sys.base_prefix).resolve() / 'lib')
    # Homebrew extension modules link against versioned dylibs outside the framework.
    # JXA needs the root itself and metadata on system directories to load its components.
    code = (source, converter, converter.with_name('preview_image.py'))
    return f'''(version 1)
(deny default)
(allow process-fork)
(allow process-exec* {_paths(tools, "literal")})
(allow signal (target same-sandbox))
(allow process-info* (target self))
(allow sysctl-read (sysctl-name-prefix "hw.")(sysctl-name-prefix "machdep.cpu.")
    (sysctl-name {' '.join(map(quote, _SYSCTL))}))
(allow ipc-posix-shm-read-data (ipc-posix-name "apple.shm.notification_center"))
(allow mach-lookup {_paths(('com.apple.' + n for n in _MACH[:4]), 'global-name')}{_paths(marks, 'global-name')})
(allow file-read* (literal "/"){_paths(libraries)}{_paths(code + tools + _DEV, 'literal')}
    (regex #"^/(opt/homebrew|usr/local)/Cellar/[^/]+/[^/]+/lib/[^/]+[.]dylib$"))
(allow file-read-metadata (subpath "/System")(literal "/usr")(literal "/usr/bin")(literal "/dev")
    {_paths(sorted({p for f in code + (scratch,) for p in f.parents}), 'literal')})
(allow file-read* file-write* (subpath {quote(scratch)}))
(deny file-write* (literal {quote(scratch)}))
(deny file-read* file-write* (regex #"[.][sS][eE][cC][rR][eE][tT](/|$)"))
''' + _GRAPHICS + _DECODER
