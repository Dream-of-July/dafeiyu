"""Trusted bootstrap. Apply Seatbelt before loading any converter or reading the input."""
import ctypes
import runpy
import sys


def main():
    # Starting Python via sandbox-exec would grant every decoder permission
    # to exec Python again. Install the same SBPL policy from inside the child.
    lib = ctypes.CDLL('/usr/lib/libsandbox.1.dylib')
    lib.sandbox_init.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_char_p)]
    error = ctypes.c_char_p()
    policy = sys.stdin.buffer.read()
    sys.stdin.close()
    if not policy or lib.sandbox_init(policy, 0, ctypes.byref(error)):
        sys.exit(1)
    sys.argv.pop(0)
    runpy.run_path(sys.argv[0], run_name='__main__')


if __name__ == '__main__':
    main()
