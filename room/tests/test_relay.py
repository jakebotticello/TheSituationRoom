"""RelayScanner's per-arc skip (oc#112): an arc whose folder mtimes haven't moved, and that owes no Desk import, is not
re-walked, and the events and arc rows it yields match a full scan of the same tree.

    python -m unittest room.tests.test_relay
"""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import relay

ARC, OTHER = "A_one", "B_two"


class FakeStore:
    def __init__(self):
        self.events, self.arcs = {}, []

    def upsert_event(self, ev):
        self.events[ev["id"]] = ev

    def set_arcs(self, arcs):
        self.arcs = arcs

    def set_error(self, key, value):
        pass


def put(root, arc, folder, name, body="hello"):
    p = pathlib.Path(root) / arc / folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\nrelay-kind: report\n---\n\n{body}\n", encoding="utf-8")
    return p


class PendingThenFilled(unittest.TestCase):
    """G125: the boot no longer scans before the bind, so a store holds no arcs and no events until the first scan ends."""

    def test_a_store_is_empty_before_the_first_scan_and_filled_after_it(self):
        with tempfile.TemporaryDirectory() as root:
            put(root, ARC, "inbox", "from_a_to_b_1.md")
            store = FakeStore()
            scanner = relay.RelayScanner(store, root=root)
            self.assertEqual(store.arcs, [])
            self.assertEqual(store.events, {})
            scanner.scan()
            self.assertEqual([row["arc"] for row in store.arcs], [ARC])
            self.assertIn(f"relay:{ARC}/from_a_to_b_1.md", store.events)


class ScanSkip(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        os.makedirs(os.path.join(self.root, ARC, "read"))
        put(self.root, ARC, "inbox", "from_a_to_b_1.md")
        put(self.root, OTHER, "inbox", "from_a_to_b_1.md")
        self.store = FakeStore()
        self.scanner = relay.RelayScanner(self.store, root=self.root)
        self.scan()

    def tearDown(self):
        self._tmp.cleanup()

    def scan(self):
        """One pass, then the Desk import that clears dirty_arcs (the daemon does both each tick)."""
        self.scanner.scan()
        self.scanner.dirty_arcs.clear()

    def walked(self):
        """The arcs one pass re-read files in."""
        with mock.patch.object(self.scanner, "_read", wraps=self.scanner._read) as read:
            self.scan()
        return sorted({pathlib.Path(c.args[0]).parts[-3] for c in read.call_args_list})

    def test_an_unchanged_tree_is_not_re_walked(self):
        self.assertEqual(self.walked(), [])

    def test_only_the_arc_with_a_new_file_is_re_walked(self):
        put(self.root, ARC, "inbox", "from_a_to_b_2.md")
        self.assertEqual(self.walked(), [ARC])
        self.assertIn(f"relay:{ARC}/from_a_to_b_2.md", self.store.events)

    def test_an_arc_still_owing_its_desk_import_is_re_walked(self):
        self.scanner.dirty_arcs.add(OTHER)
        self.assertEqual(self.walked(), [OTHER])

    def test_an_incremental_scan_matches_a_full_scan_through_a_move_and_a_marker(self):
        put(self.root, ARC, "inbox", "from_a_to_all_2.md")
        self.scan()
        os.replace(os.path.join(self.root, ARC, "inbox", "from_a_to_b_1.md"), os.path.join(self.root, ARC, "read", "from_a_to_b_1.md"))
        self.scan()
        put(self.root, ARC, "inbox", "from_a_to_all_2.md.b.read", "")
        self.scan()
        fresh_store = FakeStore()
        fresh = relay.RelayScanner(fresh_store, root=self.root)
        fresh.scan()
        self.assertEqual(self.scanner._fingerprint, fresh._fingerprint)
        self.assertEqual(self.store.arcs, fresh_store.arcs)
        self.assertEqual({k: v["read_by"] for k, v in self.store.events.items()},
                         {k: v["read_by"] for k, v in fresh_store.events.items()})

    def test_a_new_arc_is_seen_at_once(self):
        put(self.root, "C_three", "inbox", "from_a_to_b_1.md")
        self.scan()
        self.assertIn("C_three", [row["arc"] for row in self.store.arcs])

    def test_an_edit_in_place_is_picked_up_by_the_periodic_full_rescan(self):
        path = put(self.root, ARC, "inbox", "from_a_to_b_1.md")
        path.write_text("---\nrelay-kind: report\n---\n\nedited\n", encoding="utf-8")
        st = path.stat()
        os.utime(path, (st.st_atime, st.st_mtime + 5))
        seen = []
        for _ in range(relay.FULL_RESCAN_EVERY):
            self.scan()
            seen.append("edited" in self.store.events[f"relay:{ARC}/from_a_to_b_1.md"]["body"])
        self.assertFalse(seen[0])
        self.assertTrue(seen[-1])


if __name__ == "__main__":
    unittest.main()
