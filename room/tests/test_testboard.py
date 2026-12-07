"""The test board: state\\tests\\tsar\\*.json into /api/state.tests and the SSE event `tests`."""
import json
import os
import pathlib
import tempfile
import time
import unittest

from room import config
from room.store import Store
from room.testboard import TestBoard, stale_reason


class Board(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.store = Store()
        self.sub = self.store.subscribe()
        self.tb = TestBoard(self.store, root=self.root)

    def tearDown(self):
        self.store.unsubscribe(self.sub)
        self._tmp.cleanup()

    def published(self):
        out = []
        while not self.sub.empty():
            out.append(self.sub.get_nowait())
        return [d for n, d in out if n == "tests"]

    def write(self, name, obj):
        p = self.root / name
        p.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
        os.utime(p, ns=(time.time_ns(), time.time_ns()))
        return p

    def test_rows_verbatim_and_a_bad_file_is_a_red_row(self):
        row = {"suite": "room", "section": "tests", "label": "slice3", "passed": 31, "total": 31, "ok": True, "ran_at": "t"}
        self.write("room.slice3.json", row)
        self.write("room.broken.json", "{not json")
        self.write("room.slice3.json.tmp", "{}")                 # a .tmp is never a row
        self.assertTrue(self.tb.pass_())
        rows = self.store.state()["tests"]
        self.assertEqual([r["file"] for r in rows], ["room.broken.json", "room.slice3.json"])
        self.assertEqual({k: rows[1][k] for k in row}, row)
        self.assertEqual((rows[0]["suite"], rows[0]["ok"]), ("room.broken", False))
        self.assertIn("error", rows[0])
        self.assertEqual(len(self.published()), 1)

    def test_publishes_only_on_change(self):
        self.write("a.json", {"suite": "a", "ok": True})
        self.tb.pass_()
        self.published()
        self.assertFalse(self.tb.pass_())
        self.assertEqual(self.published(), [])
        self.write("a.json", {"suite": "a", "ok": False, "extra": "longer"})
        self.assertTrue(self.tb.pass_())
        self.assertEqual(self.published()[0][0]["ok"], False)

    def test_a_row_is_stale_unless_a_clean_run_of_main_at_its_head(self):
        """P10-7: a worktree result must never read as main's."""
        main, head = str(self.root / "main"), "a" * 40
        row = {"suite": "room.x", "ok": True, "checkout": main, "revision": head, "dirty": False}
        why = lambda **kw: stale_reason(dict(row, **kw), main, head)
        self.assertIsNone(why())
        self.assertIn("another checkout", why(checkout=str(self.root / "wt" / "cc11")))
        self.assertIn("ran at bbbbbbbb, main is at aaaaaaaa", why(revision="b" * 40))
        self.assertIn("dirty", why(dirty=True))
        self.assertIn("no revision", stale_reason({"suite": "room.old", "ok": True}, main, head))
        self.assertIsNone(stale_reason({"suite": "room.bad", "ok": False, "error": "x"}, main, head), "an error row is already red")
        landing = {"suite": "room.landing", "ok": True, "revision": head}                 # testpublish: a revision, no checkout
        self.assertIsNone(stale_reason(landing, main, head))

    def test_a_landing_makes_every_row_stale_and_republishes(self):
        head = ["a" * 40]
        tb = TestBoard(self.store, root=self.root, repo=str(self.root / "main"))
        tb.head = lambda: head[0]
        self.write("room.x.json", {"suite": "room.x", "ok": True, "checkout": str(self.root / "main"),
                                   "revision": "a" * 40, "dirty": False})
        tb.pass_()
        self.assertNotIn("stale", self.store.state()["tests"][0])
        head[0] = "b" * 40                                        # main moved; no file changed
        self.assertTrue(tb.pass_())
        self.assertIn("main is at bbbbbbbb", self.store.state()["tests"][0]["stale"])

    def test_a_missing_dir_is_an_empty_board(self):
        tb = TestBoard(self.store, root=self.root / "nope")
        tb.pass_()
        self.assertEqual(self.store.state()["tests"], [])

    def test_project_board_reads_its_own_state_folder(self):
        old = config.STATE
        config.STATE = self.root
        self.addCleanup(setattr, config, "STATE", old)
        project_root = self.root / "tests" / "PROJECT_B"
        project_root.mkdir(parents=True)
        (project_root / "b.json").write_text(json.dumps({"suite": "B", "ok": True}), encoding="utf-8")
        TestBoard(self.store, arc="PROJECT_B").pass_()
        state = self.store.state()
        self.assertEqual(state["tests_by_arc"]["PROJECT_B"][0]["suite"], "B")
        self.assertEqual(state["tests"], [], "B's file does not replace tsar's test board")


if __name__ == "__main__":
    unittest.main()
