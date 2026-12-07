"""P49-39: a room that refuses to boot leaves its reason where the owner's switchboard can read it (room/boot_failure.py)."""
import datetime
import io
import json
import pathlib
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

from room import boot_failure

REFUSAL = "room: not booting: seat registry will not read"


class Guarded(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        self.file = self.home / boot_failure.NAME

    def refuse(self, text=REFUSAL):
        def start():
            raise SystemExit(text)
        return start

    def test_a_refused_boot_is_recorded_in_the_hosts_shape_and_the_exit_is_unchanged(self):
        with self.assertRaises(SystemExit) as caught:
            boot_failure.guarded(str(self.home), self.refuse())
        self.assertEqual(caught.exception.code, REFUSAL)
        doc = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertEqual((doc["phase"], doc["reason"]), ("failed", REFUSAL))
        stamp = datetime.datetime.fromisoformat(doc["since"])
        self.assertLess(abs((datetime.datetime.now(datetime.timezone.utc) - stamp).total_seconds()), 60)
        self.assertEqual(boot_failure.read(str(self.home)), {"reason": REFUSAL, "since": doc["since"]})

    def test_a_good_start_returns_its_runtime_and_clears_a_stale_file_from_an_earlier_failed_boot(self):
        """engi19's pin: a leftover never outlives the next good boot."""
        self.file.write_text(json.dumps({"phase": "failed", "reason": REFUSAL, "since": "2026-11-24T00:00:00+00:00"}), encoding="utf-8")
        self.assertEqual(boot_failure.guarded(str(self.home), lambda: "rt"), "rt")
        self.assertFalse(self.file.exists())
        self.assertIsNone(boot_failure.read(str(self.home)))
        self.assertEqual(boot_failure.guarded(str(self.home), lambda: "rt2"), "rt2")           # nothing to clear is fine

    def test_only_a_room_refusal_is_recorded(self):
        for exc in (SystemExit("room: --room uses its registered port; do not override it"), SystemExit(0), SystemExit(2), SystemExit(None),
                    KeyboardInterrupt(), RuntimeError("boom")):
            with self.subTest(exc=repr(exc)):
                def start(exc=exc):
                    raise exc
                with self.assertRaises(type(exc)):
                    boot_failure.guarded(str(self.home), start)
                self.assertFalse(self.file.exists())

    def test_no_home_neither_writes_nor_clears_and_the_start_still_runs(self):
        with mock.patch.object(boot_failure, "record") as record, mock.patch.object(boot_failure, "clear") as clear:
            self.assertEqual(boot_failure.guarded(None, lambda: "rt"), "rt")
            with self.assertRaises(SystemExit):
                boot_failure.guarded("", self.refuse())
        record.assert_not_called()
        clear.assert_not_called()

    def test_a_write_that_fails_names_itself_on_stderr_and_the_original_exit_still_raises(self):
        err = io.StringIO()
        with mock.patch.object(boot_failure.jsonstore, "write_atomic", side_effect=PermissionError("denied")), redirect_stderr(err):
            with self.assertRaises(SystemExit) as caught:
                boot_failure.guarded(str(self.home), self.refuse())
        self.assertEqual(caught.exception.code, REFUSAL)
        self.assertIn("not recorded: PermissionError", err.getvalue())

    def test_a_clear_that_fails_names_itself_and_the_runtime_still_comes_back(self):
        self.file.write_text("{}", encoding="utf-8")
        err = io.StringIO()
        with mock.patch.object(boot_failure.os, "unlink", side_effect=PermissionError("locked")), redirect_stderr(err):
            self.assertEqual(boot_failure.guarded(str(self.home), lambda: "rt"), "rt")
        self.assertIn("not cleared: PermissionError", err.getvalue())

    def test_a_long_reason_is_cut_at_the_cap_on_the_way_in_and_out(self):
        boot_failure.record(str(self.home), "room: not booting: " + "x" * 2000)
        self.assertEqual(len(json.loads(self.file.read_text(encoding="utf-8"))["reason"]), boot_failure.MAX_REASON)
        self.file.write_text(json.dumps({"phase": "failed", "reason": "y" * 2000, "since": "t"}), encoding="utf-8")
        self.assertEqual(len(boot_failure.read(str(self.home))["reason"]), boot_failure.MAX_REASON)

    def test_a_later_refusal_replaces_the_record_and_a_missing_home_dir_is_made(self):
        deep = self.home / "not" / "yet"
        with self.assertRaises(SystemExit):
            boot_failure.guarded(str(deep), self.refuse("room: not booting: first"))
        with self.assertRaises(SystemExit):
            boot_failure.guarded(str(deep), self.refuse("room: not booting: second"))
        self.assertEqual(boot_failure.read(str(deep))["reason"], "room: not booting: second")


class Wiring(unittest.TestCase):
    def test_main_starts_the_runtime_only_through_the_guard(self):
        """room.__main__ binds the room's identity at import, so its wiring is pinned from the source text, not imported."""
        text = (pathlib.Path(__file__).resolve().parent.parent / "__main__.py").read_text(encoding="utf-8")
        self.assertRegex(text, r"boot_failure\.guarded\(os\.environ\.get\(\"ROOM_HOME\"\),\s*lambda: runtime\.start\(")
        self.assertEqual(len(re.findall(r"runtime\.start\(", text)), 1)


if __name__ == "__main__":
    unittest.main()
