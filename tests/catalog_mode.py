"""Expectations for the active, validated catalog. Never skip on load errors."""
import unittest

from luo import snow_catalog

EXTENDED = bool(snow_catalog.SHA512)
COUNTS = (dict(total=227, free=188, grant=18, sealed=21) if EXTENDED else
          dict(total=40, free=31, grant=3, sealed=6))
requires_sdk = unittest.skipUnless(EXTENDED, 'requires extended actions in luo/_sdk_local.json')
