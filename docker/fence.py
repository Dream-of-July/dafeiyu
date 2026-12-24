"""UID-drop and optional bubblewrap fences for the Docker runtime.

The supervisor (root) spawns three unprivileged users: ``dafeiyu`` (10001,
the workbench), ``workshop`` (10002, workshop tools and update tests) and
``media`` (10003, untrusted QQ media decoding, no data-directory access).
"""
import ctypes
import os
import resource
import shutil
import signal
import subprocess
import time

USERS = {'dafeiyu': (10001, 10001), 'workshop': (10002, 10002), 'media': (10003, 10003)}
PROTECTED = ('.git', '.runtime', 'published', 'active.json', 'incidents.jsonl', 'prompt_overlay.md')
WRITABLE_DIRS = ('tools', 'tests', 'hooks', 'notes', 'state')
_PR_SET_NO_NEW_PRIVS = 38

# Resolve libc and prctl signature once at import time so preexec_fn never
# calls dlopen after fork inside a multithreaded supervisor.
_LIBC = None
try:
    _LIBC = ctypes.CDLL('libc.so.6', use_errno=True)
    _LIBC.prctl.argtypes = (ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong,
                            ctypes.c_ulong, ctypes.c_ulong)
    _LIBC.prctl.restype = ctypes.c_int
except (OSError, AttributeError):
    _LIBC = None


def ids(name):
    return USERS[name]


def drop_to(uid, gid, *, umask=0o077):
    """preexec helper: shed groups, set gid/uid, umask, deny privilege escalation."""
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    os.umask(umask)
    if _LIBC is None or _LIBC.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        os._exit(126)


def limits(cpu=120, nofile=256, nproc=64, fsize=32 * 1024 * 1024):
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_NOFILE, (nofile, nofile))
    resource.setrlimit(resource.RLIMIT_NPROC, (nproc, nproc))
    resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))


def preexec_for(name, *, with_limits=True, media_limits=False, umask=0o077):
    uid, gid = USERS[name]

    def apply():
        drop_to(uid, gid, umask=umask)
        if media_limits:
            limits(cpu=30, nofile=128, nproc=256, fsize=32 * 1024 * 1024)
        elif with_limits:
            limits()

    return apply


def check_bwrap():
    """Probe bwrap in the same unprivileged user context tools/tests run under."""
    if os.environ.get('DAFEIYU_BWRAP') == '0':
        return False
    binary = shutil.which('bwrap')
    if not binary:
        return False
    command = [binary, '--ro-bind', '/', '/', '--unshare-user', '--unshare-pid',
               '--unshare-ipc', '--die-with-parent', '/bin/true']
    preexec = preexec_for('workshop', with_limits=False) if os.geteuid() == 0 else None
    try:
        done = subprocess.run(command, capture_output=True, timeout=5,
                              stdin=subprocess.DEVNULL, preexec_fn=preexec)
        return done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def bwrap_wrap(bwrap, *, workspace=None, writable_subdirs=(), network=True,
               media=False, extra_binds=(), extra_ro_binds=()):
    """Wrap a command with a minimal root view.

    For ``media=True`` only system binaries/libs and ``extra_ro_binds`` are
    mounted; ``/data`` and ``/etc/resolv.conf`` are completely absent.
    For workshop/test runs, ``workspace`` is mounted read-only at top level and
    only existing ``writable_subdirs`` are re-bound read-write, so protected
    entries cannot be created or modified even before they exist.
    """
    args = [bwrap,
            '--ro-bind', '/usr', '/usr',
            '--ro-bind', '/bin', '/bin',
            '--ro-bind', '/lib', '/lib',
            '--ro-bind-try', '/lib64', '/lib64',
            '--ro-bind-try', '/etc/ld.so.cache', '/etc/ld.so.cache',
            '--ro-bind-try', '/etc/alternatives', '/etc/alternatives',
            '--proc', '/proc',
            '--dev', '/dev',
            '--tmpfs', '/tmp',
            '--unshare-user', '--unshare-pid', '--unshare-ipc', '--die-with-parent']
    if not media:
        for path in ('/etc/ssl', '/etc/ca-certificates', '/etc/resolv.conf',
                     '/etc/hosts', '/etc/nsswitch.conf', '/etc/passwd',
                     '/etc/group', '/etc/localtime'):
            args += ['--ro-bind-try', path, path]
    if not network or media:
        args.append('--unshare-net')
    if workspace:
        ws = str(workspace)
        if writable_subdirs:
            args += ['--ro-bind', ws, ws]
            for name in writable_subdirs:
                target = os.path.join(ws, name)
                if os.path.isdir(target):
                    args += ['--bind', target, target]
        else:
            args += ['--bind', ws, ws]
    for path in extra_ro_binds:
        if os.path.exists(path):
            args += ['--ro-bind', str(path), str(path)]
    for path in extra_binds:
        if os.path.exists(path):
            args += ['--bind', str(path), str(path)]
    args += ['--chdir', str(workspace or '/tmp')]
    return args


def _is_zombie(pid_name):
    try:
        with open(f'/proc/{pid_name}/stat', 'rb') as handle:
            raw = handle.read(256)
        end = raw.rfind(b')')
        return end != -1 and raw[end + 2:end + 3] == b'Z'
    except OSError:
        return True


def sweep_uid(uid, rounds=5):
    """Kill leftover live processes of a dropped user (setsid escapees included)."""
    for _ in range(rounds):
        found = 0
        for name in os.listdir('/proc') if os.path.isdir('/proc') else []:
            if not name.isdigit() or int(name) == os.getpid():
                continue
            try:
                if os.stat(f'/proc/{name}').st_uid != uid or _is_zombie(name):
                    continue
                os.kill(int(name), signal.SIGKILL)
                found += 1
            except (OSError, ValueError):
                continue
        if not found:
            break
        time.sleep(.05)


def kill_group(child):
    if child is None:
        return
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def group_rss(pid):
    try:
        from platforms.linux import process_group_rss
        return process_group_rss(pid)
    except Exception:
        return 0


def watch_memory(child, memory_mb, cancelled=lambda: False, deadline_seconds=900):
    """Poll /proc every 250 ms; return True when the tree was killed for memory."""
    deadline = time.monotonic() + deadline_seconds
    limit = memory_mb * 1024 * 1024 if memory_mb else 0
    while child.poll() is None and not cancelled() and time.monotonic() < deadline:
        if limit and group_rss(child.pid) > limit:
            return True
        time.sleep(.25)
    return False
