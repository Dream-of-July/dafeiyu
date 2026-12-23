"""Native operations used by the shared application."""
import sys

if sys.platform == 'win32':
    from . import windows as native
elif sys.platform == 'darwin':
    from . import macos as native
else:
    from . import linux as native
