"""P56-10: the room's Eastern zone resolves on a machine with no time-zone database, from the pinned tzdata the release carries, and a
zone that still does not resolve fails by name (room.tzcheck), before the host is ever started."""
import hashlib
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from zoneinfo import ZoneInfoNotFoundError

from room import tzcheck

REPO = pathlib.Path(__file__).resolve().parents[2]
VENDOR = REPO / "vendor" / "tzdata"


def isolated_resolves():
    """Does the zone resolve under -I with nothing vendored? True on a box with a system time-zone database, False on a clean Windows one."""
    done = subprocess.run([sys.executable, "-I", "-c", "import zoneinfo; zoneinfo.ZoneInfo('America/New_York')"], capture_output=True, timeout=60)
    return done.returncode == 0


class Resolution(unittest.TestCase):
    def test_eastern_is_the_new_york_zone(self):
        self.assertEqual(tzcheck.eastern().key, "America/New_York")

    def test_the_vendored_folder_goes_last_on_the_path_and_only_once(self):
        path = ["system"]
        with mock.patch.object(tzcheck.sys, "path", path):
            tzcheck.eastern()
            tzcheck.eastern()
        self.assertEqual(path, ["system", str(tzcheck.VENDOR)])

    def test_an_unresolvable_zone_raises_the_named_error_with_what_was_looked_at(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(tzcheck, "ZoneInfo", side_effect=ZoneInfoNotFoundError("x")):
            for vendor, held in ((pathlib.Path(tmp) / "none", "absent"), (pathlib.Path(tmp), "present but did not resolve it")):
                with mock.patch.object(tzcheck, "VENDOR", vendor):
                    with self.assertRaises(tzcheck.TzdataMissing) as caught:
                        tzcheck.eastern()
                message = str(caught.exception)
                for part in ("tzdata missing", "America/New_York", sys.executable, str(vendor), held):
                    self.assertIn(part, message)


class AsAScript(unittest.TestCase):
    """The install runs room/tzcheck.py under -I with the interpreter python.txt records."""
    def run_script(self, script):
        return subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True, timeout=60)

    def test_the_release_tree_resolves_under_isolation_from_its_vendored_copy(self):
        done = self.run_script(REPO / "room" / "tzcheck.py")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("America/New_York resolves on", done.stdout)

    def test_a_tree_with_no_vendored_copy_fails_by_name_on_a_machine_with_no_database(self):
        if isolated_resolves():
            self.skipTest("this machine has a system time-zone database; the red case needs a clean Windows one")
        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp) / "room").mkdir()
            shutil.copyfile(REPO / "room" / "tzcheck.py", pathlib.Path(tmp) / "room" / "tzcheck.py")
            done = self.run_script(pathlib.Path(tmp) / "room" / "tzcheck.py")
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("tzdata missing", done.stderr)
        self.assertIn("absent", done.stderr)


class Vendored(unittest.TestCase):
    TEXT = (VENDOR / "VENDORED.txt").read_text(encoding="utf-8")

    def files(self):
        """The package's own files: Python writes __pycache__ beside any package it imports (git ignores them), and they are not the wheel's."""
        return sorted(p for p in (VENDOR / "tzdata").rglob("*") if p.is_file() and "__pycache__" not in p.parts)

    def test_the_tree_digest_in_vendored_txt_is_the_tree(self):
        rows = sorted((p.relative_to(VENDOR).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest()) for p in self.files())    # sorted as text, not as Paths
        lines = "".join(f"{name} {digest}\n" for name, digest in rows)
        self.assertIn(f"TREE_SHA256 {hashlib.sha256(lines.encode('ascii')).hexdigest()}", self.TEXT)

    def test_the_file_count_is_the_one_recorded(self):
        self.assertIn(f"({len(self.files())} files,", self.TEXT)

    def test_vendored_txt_names_the_pinned_version_and_carries_the_license(self):
        self.assertIn("tzdata==2026.3", self.TEXT)
        self.assertIn("Licensed under the Apache License, Version 2.0", self.TEXT)


if __name__ == "__main__":
    unittest.main()
