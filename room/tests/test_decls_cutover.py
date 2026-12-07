"""orch#53 S5: the relay-declarations cutover (room/decls_cutover.py) and the reader-path choice in room/config.py.

Pinned: the import refuses while any librarian runs, copies the declaration records exactly, never over an existing file, and is
undone when the room's parser reads the copy differently; the marker needs a verifying import and no librarian; rollback refuses
once the first-write flag exists; the room's DECLS_PATH is chosen at process start from the marker and the room reports that value."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from room import canon_decls, decls_cutover, roster
from room.registry_import import RegistryError

REPO = Path(__file__).resolve().parents[2]
REAL_SCAN = decls_cutover.running_librarians                 # the Cutover fixture replaces the module's; this one is the real scan
OLD = {
    "sidA": {"decl": {"harness_id": "hA", "seat": "CC", "instance": "cc1", "arc": "P_one", "session": "S1", "what_for": "a",
                      "declared_utc": "2026-10-01T10:00:00Z"}, "instance": "codex", "last_call_utc": "2026-10-01T10:01:00Z",
             "last_tool": "declare", "heartbeat": False, "seen": {"x": 1}, "anchors": 3},
    "sidB": {"decl": {"arc": "P_two", "instance": "cx1", "seat": "CX", "declared_utc": "2026-10-02T10:00:00Z"}, "instance": "codex"},
    "sidC": {"seen": {"y": 2}, "anchors": 1, "last_seen": 5},                                    # an anchor-only record: not a declaration
    "sidD": {"decl": {"harness_id": "hD", "seat": "OC", "instance": "oc", "undeclared_from_arc": "P_old",
                      "undeclared_utc": "2026-10-03T10:00:00Z", "declared_utc": "2026-10-01T09:00:00Z"}},
}


class Cutover(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.base / "anchor_sessions.json"
        self.source.write_text(json.dumps(OLD), encoding="utf-8")
        self.decls = canon_decls.Decls(self.base / "machine", rooms_off=lambda path: [])
        self.librarians = []
        patch = mock.patch.object(decls_cutover, "running_librarians", lambda: list(self.librarians))
        patch.start()
        self.addCleanup(patch.stop)

    def new(self):
        return json.loads(self.decls.path.read_text(encoding="utf-8"))


class Import(Cutover):
    def test_it_copies_every_declaration_record_as_is_and_the_room_parser_reads_both_the_same(self):
        report = decls_cutover.import_decls(self.source, self.decls)
        self.assertEqual(report["records"], 3)
        self.assertEqual(self.new(), {k: OLD[k] for k in ("sidA", "sidB", "sidD")})
        self.assertEqual(roster.load_declarations(self.source), roster.load_declarations(self.decls.path))
        self.assertEqual(roster.load_declarations(self.decls.path)["hD"]["arc"], None)
        self.assertEqual(json.loads(self.source.read_text(encoding="utf-8")), OLD)                  # the source is never written

    def test_a_running_librarian_refuses_before_anything_is_written(self):
        self.librarians = [4242]
        with self.assertRaisesRegex(RegistryError, r"^canon_librarian\.py is still running \(pids \[4242\]\); stop every old librarian first$"):
            decls_cutover.import_decls(self.source, self.decls)
        self.assertFalse(self.decls.path.exists())

    def test_it_never_overwrites_and_leaves_the_first_import_intact(self):
        decls_cutover.import_decls(self.source, self.decls)
        before = self.decls.path.read_bytes()
        with self.assertRaisesRegex(RegistryError, "already exists"):
            decls_cutover.import_decls(self.source, self.decls)
        self.assertEqual(self.decls.path.read_bytes(), before)

    def test_a_copy_the_parser_reads_differently_is_deleted_and_refused(self):
        rows = iter([{"hA": {"seat": "CC"}}, {"hA": {"seat": "OC"}}])
        with mock.patch.object(decls_cutover.roster, "load_declarations", lambda path: next(rows)):
            with self.assertRaisesRegex(RegistryError, "reads .* differently"):
                decls_cutover.import_decls(self.source, self.decls)
        self.assertFalse(self.decls.path.exists())

    def test_a_missing_or_corrupt_source_refuses_by_name(self):
        for text, why in ((None, "is missing"), ("{bad", "will not read"), ("[1]", "not a JSON object")):
            with self.subTest(source=text):
                missing = self.base / "other.json"
                if text is not None:
                    missing.write_text(text)
                with self.assertRaisesRegex(RegistryError, why):
                    decls_cutover.import_decls(missing, self.decls)
        self.assertFalse(self.decls.path.exists())

    def test_the_librarian_scan_finds_a_real_process_and_loses_it_when_it_ends(self):
        """A positive control for the instrument: a python.exe whose command line names canon_librarian is found, then is not."""
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)  # canon_librarian.py"])
        self.addCleanup(child.kill)
        deadline = time.monotonic() + 15
        found = []
        while time.monotonic() < deadline and child.pid not in found:
            found = REAL_SCAN()
            time.sleep(0.2)
        self.assertIn(child.pid, found)
        child.kill()
        child.wait(10)
        self.assertNotIn(child.pid, REAL_SCAN())


class Marker(Cutover):
    def test_the_marker_needs_a_verifying_import_and_no_librarian(self):
        with self.assertRaisesRegex(RegistryError, "is missing"):
            decls_cutover.set_marker(self.source, self.decls)                    # nothing imported
        decls_cutover.import_decls(self.source, self.decls)
        self.librarians = [7]
        with self.assertRaisesRegex(RegistryError, "still running"):
            decls_cutover.set_marker(self.source, self.decls)
        self.librarians = []
        self.source.write_text(json.dumps({**OLD, "sidA": {**OLD["sidA"], "decl": {**OLD["sidA"]["decl"], "what_for": "drifted"}}}))
        with self.assertRaisesRegex(RegistryError, "differ"):
            decls_cutover.set_marker(self.source, self.decls)                    # the old file moved after the import
        self.assertFalse(self.decls.marker.exists())
        self.source.write_text(json.dumps(OLD))
        decls_cutover.set_marker(self.source, self.decls)
        self.assertTrue(self.decls.marker.exists())
        with self.assertRaisesRegex(RegistryError, "already exists"):
            decls_cutover.set_marker(self.source, self.decls)


class Rollback(Cutover):
    def test_it_removes_the_marker_only_before_the_first_write(self):
        with self.assertRaisesRegex(RegistryError, "nothing to roll back"):
            decls_cutover.rollback(self.decls)
        self.decls.folder.mkdir(parents=True, exist_ok=True)
        self.decls.marker.write_bytes(b"")
        decls_cutover.rollback(self.decls)
        self.assertFalse(self.decls.marker.exists())
        self.decls.marker.write_bytes(b"")
        self.decls.written.write_bytes(b"1")
        with self.assertRaisesRegex(RegistryError, "rollback refused: decls_written exists"):
            decls_cutover.rollback(self.decls)
        self.assertTrue(self.decls.marker.exists())


class ReaderPath(unittest.TestCase):
    """config.DECLS_PATH is chosen once, at import (the machine folder's store, or ROOM_DECLS); the other readers hold that value."""

    def path_in(self, localappdata, **env):
        code = ("import json\nfrom room import config, roster\n"
                "try:\n    rows = sorted(roster.load_declarations())\nexcept Exception:\n    rows = None\n"
                "print(json.dumps([str(config.DECLS_PATH), rows]))")
        done = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(REPO)!r})\n{code}"], cwd=REPO,
                              capture_output=True, text=True, timeout=60,
                              env={**{k: v for k, v in os.environ.items() if not k.startswith("ROOM_")},
                                   "LOCALAPPDATA": str(localappdata), "ROOM_HOME": str(localappdata / "home"), **env})
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.splitlines()[-1])

    def test_the_default_is_the_machine_store_with_or_without_the_marker(self):
        """P49-13: there is no other default. The marker is the write gate (canon_decls), no longer the reader's chooser."""
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp)
            machine = local / "TSaR" / "machine"
            machine.mkdir(parents=True)
            (machine / "canon_decls.json").write_text(json.dumps({"s": {"decl": {"harness_id": "hNew", "seat": "CC", "instance": "cc1"}}}))
            self.assertEqual(self.path_in(local), [str(machine / "canon_decls.json"), ["hNew"]])
            (machine / "decls_moved").write_bytes(b"")
            new_path, rows = self.path_in(local)
            self.assertEqual((new_path, rows), (str(machine / "canon_decls.json"), ["hNew"]))      # roster's default follows config
            self.assertEqual(self.path_in(local, ROOM_DECLS=str(local / "elsewhere.json"))[0], str(local / "elsewhere.json"))

    def test_the_readers_hold_config_decls_path_and_nothing_of_their_own(self):
        """approve captures it at construction (after import), seatreg and roster take None to mean config.DECLS_PATH at call."""
        approve, seatreg = (REPO / "room" / f"{name}.py" for name in ("approve", "seatreg"))
        self.assertIn("self.decls_path = config.DECLS_PATH", approve.read_text(encoding="utf-8"))
        self.assertIn("self.decls_path = None", seatreg.read_text(encoding="utf-8"))
        self.assertIn("jsonstore.peek(str(path or config.DECLS_PATH), strict=True)", (REPO / "room" / "roster.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
