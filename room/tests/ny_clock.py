"""P49-23: a test module whose fixtures are New York wall-clock stamps ('2026-09-23 06:50:00 ET   [WH clock]') pins the machine's zone to New York.

relay.written_at_utc reads a stamp in config.ET, which is the machine config's time_zone, and a bare test profile has none (UTC). A module calls
pin() from setUpModule; config.TIME_ZONE and config.ET read New York for that module and are restored at its end.
"""
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from room import config


def pin():
    for name, value in (("TIME_ZONE", "America/New_York"), ("ET", ZoneInfo("America/New_York"))):
        patch = mock.patch.object(config, name, value)
        patch.start()
        unittest.addModuleCleanup(patch.stop)
