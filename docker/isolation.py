"""Child-only Linux restrictions. Refuse to decode if the required policy cannot load."""
import ctypes as c
import errno
import os
import resource


def offline():
    # libseccomp resolves syscall numbers for both amd64 and arm64. No sockets
    # are inherited. Descendants inherit the filter, including across exec.
    lib = c.CDLL('libseccomp.so.2')
    lib.seccomp_init.restype = c.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [c.c_char_p]
    lib.seccomp_release.restype = None
    lib.seccomp_rule_add.argtypes = [c.c_void_p, c.c_uint32, c.c_int, c.c_uint]
    lib.seccomp_load.argtypes = lib.seccomp_release.argtypes = [c.c_void_p]
    ctx = lib.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise OSError
    try:
        for name in (b'socket', b'socketpair', b'connect', b'io_uring_setup', b'io_uring_enter',
                     b'io_uring_register', b'setsid', b'setpgid', b'ptrace', b'process_vm_writev',
                     b'process_vm_readv', b'pidfd_getfd', b'unshare', b'setns'):
            nr = lib.seccomp_syscall_resolve_name(name)
            if nr < 0 or lib.seccomp_rule_add(ctx, 0x50000 | errno.EPERM, nr, 0):
                raise OSError
        if lib.seccomp_load(ctx):
            raise OSError
    finally:
        lib.seccomp_release(ctx)
    resource.setrlimit(resource.RLIMIT_AS, (1024 << 20, 1024 << 20))


def single_file(source, out):
    """Landlock v3+. Only the staged input, read-only runtime, and a fresh output tree."""
    libc = c.CDLL(None, use_errno=True)

    def call(nr, *args):
        result = libc.syscall(nr, *args)
        if result < 0:
            raise OSError(c.get_errno(), 'landlock')
        return result

    class PathRule(c.Structure):
        _pack_ = 1
        _fields_ = [('allowed_access', c.c_uint64), ('parent_fd', c.c_int32)]

    # create_ruleset, add_rule and restrict_self share numbers on these two ABIs.
    if os.uname().machine not in ('x86_64', 'aarch64'):
        raise OSError
    abi = call(444, 0, 0, 1)
    # Require TRUNCATE protection as well as read/write restrictions.
    if abi < 3:
        raise OSError
    handled = c.c_uint64((1 << 15) - 1)
    rules = call(444, c.byref(handled), c.sizeof(handled), 0)
    try:
        execute, write, read, listing = 1, 2, 4, 8
        rmdir, remove, mkdir, create, truncate = 16, 32, 128, 256, 1 << 14

        def allow(path, access):
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                call(445, rules, 1, c.byref(PathRule(access, fd)), 0)
            finally:
                os.close(fd)

        for path in ('/usr', '/lib', '/lib64', '/etc/fonts', '/var/cache/fontconfig'):
            if os.path.exists(path):
                allow(path, read | listing | execute)
        for path in ('/etc/ld.so.cache', '/etc/localtime', '/dev/urandom'):
            if os.path.exists(path):
                allow(path, read)
        allow('/dev/null', read | write)
        allow(source, read)
        allow(out, read | listing | write | create | mkdir | remove | rmdir | truncate)
        call(446, rules, 0)
    finally:
        os.close(rules)
