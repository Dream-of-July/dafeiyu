"""Select both indexes once so all importers see the same release."""
from ._sdk_file import load as _load

_catalog, _shapes = _load()
VERSION = _catalog['VERSION']
SOURCE = _catalog['SOURCE']
SHA512 = _catalog['SHA512']
ACTIONS = _catalog['ACTIONS']
