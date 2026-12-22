"""Expectations for the active, validated catalog. Never skip on load errors."""
import unittest

from luo import snow_catalog

EXTENDED = bool(snow_catalog.SHA512)
COUNTS = (dict(total=227, free=149, grant=57, sealed=21) if EXTENDED else
          dict(total=40, free=24, grant=10, sealed=6))
requires_sdk = unittest.skipUnless(EXTENDED, 'requires extended actions in luo/_sdk_local.json')
