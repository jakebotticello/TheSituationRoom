"""P49-4, P49-23: a launch refuses by name, with the fix, when the machine config's time_zone cannot be found (no tzdata, or not a zone), before room.config
binds it at import. No time_zone is UTC and needs no zone data.

    python -m unittest room.tests.test_preflight

No process is launched and no file is written; the missing case patches the one ZoneInfo constructor the check calls.
"""
import pathlib
import unittest
import zoneinfo
from unittest import mock

from room import machine_config, preflight

ROOM = pathlib.Path(__file__).resolve().parent.parent


def loaded(zone=None):
    return mock.patch.object(preflight.machine_config, "load", return_value={machine_config.ZONE_KEY: zone} if zone else {})


class Require(unittest.TestCase):
    def test_a_missing_zone_refuses_by_name_with_both_fixes(self):
        with loaded("America/Chicago"), mock.patch.object(preflight.zoneinfo, "ZoneInfo", side_effect=zoneinfo.ZoneInfoNotFoundError("No time zone found")):
            with self.assertRaises(preflight.PreflightError) as caught:
                preflight.require()
        for word in ("America/Chicago", "time_zone", "tzdata", "pip install tzdata", "pip install -r requirements.txt", "python -m room.set_zone"):
            self.assertIn(word, str(caught.exception))

    def test_a_present_zone_returns_and_changes_nothing(self):
        with loaded("America/Chicago"):
            self.assertIsNone(preflight.require())

    def test_no_time_zone_is_utc_and_looks_nothing_up(self):
        with loaded(), mock.patch.object(preflight.zoneinfo, "ZoneInfo", side_effect=AssertionError("UTC needs no zone data")):
            self.assertIsNone(preflight.require())

    def test_the_zone_it_checks_is_read_from_the_machine_config_like_config_reads_it(self):
        """The same key and default config.py binds (test_machine_config pins the binding in a fresh process)."""
        with loaded("America/Chicago") as load, mock.patch.object(preflight.zoneinfo, "ZoneInfo") as lookup:
            preflight.require()
        load.assert_called_once_with()
        lookup.assert_called_once_with("America/Chicago")


class Placement(unittest.TestCase):
    """Each launch point calls require() before it imports config (directly or through runtime), because config binds the zone at import."""

    def before(self, file, check, imported):
        text = (ROOM / file).read_text(encoding="utf-8")
        self.assertEqual(text.count(check), 1, f"{file} calls {check} once")
        self.assertLess(text.index(check), text.index(imported), f"{file}: {check} must come before {imported}")

    def test_the_room_entry_checks_before_it_imports_config(self):
        self.before("__main__.py", "preflight.require()", "from . import boot_failure, config, runtime")

    def test_the_host_entry_checks_before_it_imports_the_runtime(self):
        self.before("host.py", "preflight.require()", "from room import runtime, switchboard")


if __name__ == "__main__":
    unittest.main()
