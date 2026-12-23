"""annotate_arcs with a lock (P54-50 Fix 6): the relay pass reads each arc's folders from disk with the Store lock NOT held, and takes it
only to snapshot the rows' inputs and to set both fields of every row together.

    python -m unittest room.tests.test_annotate_arcs_lock
"""
import os
import threading
import unittest
from unittest import mock

from room import writes
from room.tests.test_writes import RelayRoot, _write


def old_annotate(arcs, root):
    """annotate_arcs as it was before Fix 6: one loop, the disk read inside it."""
    for row in arcs:
        d = os.path.join(str(root), row["arc"])
        files = writes.jake_files(d) if row.get("writable") else []
        targets = {}
        for _, _, rcpt in files:
            if rcpt not in targets:
                targets[rcpt] = writes.supersede_target(d, rcpt, files)
        row["supersede_target"] = targets.get("all") if row.get("writable") else None
        row["supersede_targets"] = targets
    return arcs


class Locked(RelayRoot):
    def setUp(self):
        super().setUp()
        self.lock = threading.RLock()
        _write(self.arc / "read" / "from_jake_to_all_002.md")
        _write(self.arc / "inbox" / "from_jake_to_occ_005.md")
        other = self.root / "U_arc"
        (other / "inbox").mkdir(parents=True)
        _write(other / "inbox" / "from_jake_to_all_007.md")

    def rows(self):
        return [{"arc": "T_arc", "writable": True}, {"arc": "U_arc", "writable": True}, {"arc": "V_arc", "writable": False}]

    def test_the_disk_is_read_with_the_store_lock_not_held(self):
        owned, real = [], writes.jake_files
        with mock.patch.object(writes, "jake_files", lambda d: owned.append(self.lock._is_owned()) or real(d)):
            writes.annotate_arcs(self.rows(), self.root, self.lock)
        self.assertEqual(owned, [False, False], "one disk read per writable arc, none under the lock")

    def test_the_rows_equal_the_old_result_on_the_same_tree(self):
        got = writes.annotate_arcs(self.rows(), self.root, self.lock)
        self.assertEqual(got, old_annotate(self.rows(), self.root))
        self.assertEqual(writes.annotate_arcs(self.rows(), self.root), got)                  # no lock: as it always was
        self.assertEqual(got[0]["supersede_targets"], {"all": "from_jake_to_all_002.md", "occ": "from_jake_to_occ_005.md"})
        self.assertEqual((got[2]["supersede_target"], got[2]["supersede_targets"]), (None, {}))

    def test_both_fields_are_set_together_with_the_lock_held(self):
        owned = []

        class Row(dict):
            def __setitem__(self, key, value):
                owned.append((key, self.lock._is_owned()))
                super().__setitem__(key, value)
        Row.lock = self.lock
        rows = [Row(arc="T_arc", writable=True), Row(arc="U_arc", writable=True)]
        owned.clear()
        writes.annotate_arcs(rows, self.root, self.lock)
        self.assertEqual(owned, [("supersede_target", True), ("supersede_targets", True)] * 2)

    def test_a_raise_in_the_disk_step_leaves_every_row_as_it_was(self):
        rows = self.rows()
        calls = []

        def boom(d):
            calls.append(d)
            if len(calls) == 2:
                raise OSError("disk went away")
            return []
        with mock.patch.object(writes, "jake_files", boom):
            with self.assertRaises(OSError):
                writes.annotate_arcs(rows, self.root, self.lock)
        self.assertEqual(rows, self.rows())

    def test_a_row_dropped_during_the_disk_read_is_harmless_and_the_rest_are_annotated(self):
        rows, real = self.rows(), writes.jake_files

        def drop(d):
            if d.endswith("T_arc"):
                rows.pop(1)                                             # another pass removed U_arc from the list mid-compute
            return real(d)
        with mock.patch.object(writes, "jake_files", drop):
            writes.annotate_arcs(rows, self.root, self.lock)
        self.assertEqual([r["arc"] for r in rows], ["T_arc", "V_arc"])
        self.assertEqual(rows[0]["supersede_target"], "from_jake_to_all_002.md")


if __name__ == "__main__":
    unittest.main()
