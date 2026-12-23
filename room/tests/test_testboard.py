"""The test board: state\\tests\\tsar\\*.json into /api/state.tests and the SSE event `tests`."""
import json
import os
import pathlib
import tempfile
import time
import unittest

from room import config, db, testboard
from room.store import Store
from room.testboard import TestBoard, stale_reason
from room.writes import RoomError


class Base(unittest.TestCase):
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


class Board(Base):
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


class Dismiss(Base):
    """P54-1: the owner dismisses a red row with a reason; the file is untouched, the dismissal lapses when the row's file changes."""
    def setUp(self):
        super().setUp()
        self.log = db.Log(self.root / "room.db")
        self.write("room.bad.json", {"suite": "room.bad", "ok": False, "passed": 1, "total": 2})
        self.tb.pass_()

    def tearDown(self):
        self.log.close()                    # Windows will not delete the temp dir under an open SQLite file
        super().tearDown()

    def row(self, stem="room.bad"):
        return next(r for r in self.store.state()["tests"] if r["file"] == stem + ".json")

    def press(self, stem="room.bad", **kw):
        body = {"arc": config.ROOM_ARC, "suite": stem, "sig": self.row(stem)["sig"], "why": "fixed on main, awaiting a clean run"}
        body.update(kw)
        return testboard.dismiss(body, self.store, self.log)

    def refused(self, status, **kw):
        with self.assertRaises(RoomError) as got:
            self.press(**kw)
        self.assertEqual(got.exception.status, status, got.exception.detail)
        return got.exception.detail

    def test_every_row_has_its_files_sig_unreadable_ones_too(self):
        self.write("room.broken.json", "{not json")
        self.tb.pass_()
        sigs = {r["file"]: r["sig"] for r in self.store.state()["tests"]}
        self.assertEqual(set(sigs), {"room.bad.json", "room.broken.json"})
        self.assertTrue(all(":" in s for s in sigs.values()))
        self.assertNotIn("error", self.row("room.bad"))
        self.assertIn("error", self.row("room.broken"))

    def test_a_dismissal_shows_on_the_row_with_no_file_change_and_an_undo_brings_it_back(self):
        self.published()
        out = self.press()
        self.assertEqual((out["action"], out["suite"]), ("dismiss", "room.bad"))
        self.assertTrue(self.tb.pass_(), "a dismissal alone republishes the rows")
        gone = self.row()["dismissed"]
        self.assertEqual((gone["by"], gone["why"], gone["event"]), ("jake", "fixed on main, awaiting a clean run", out["event"]))
        self.assertEqual(self.row()["ok"], False, "the file's own result is untouched")
        out = testboard.dismiss({"arc": config.ROOM_ARC, "suite": "room.bad", "sig": self.row()["sig"], "undo": True}, self.store, self.log)
        self.assertEqual(out["action"], "undo")
        self.assertTrue(self.tb.pass_())
        self.assertNotIn("dismissed", self.row())

    def test_a_dismissal_of_an_unreadable_file_works_and_lapses_on_a_new_run(self):
        self.write("room.broken.json", "{not json")
        self.tb.pass_()
        self.press("room.broken")
        self.tb.pass_()
        self.assertIn("dismissed", self.row("room.broken"))
        self.write("room.broken.json", "{still not json, longer}")      # a new result: the file's stat moved
        self.tb.pass_()
        self.assertNotIn("dismissed", self.row("room.broken"))
        self.assertIn("error", self.row("room.broken"), "the new red is not hidden")

    def test_a_rewritten_file_lapses_the_dismissal_and_a_stale_sig_is_refused(self):
        stale = self.row()["sig"]
        self.press()
        self.tb.pass_()
        self.write("room.bad.json", {"suite": "room.bad", "ok": False, "passed": 1, "total": 3, "extra": "longer"})
        self.tb.pass_()
        self.assertNotIn("dismissed", self.row())
        self.assertIn("newer result", self.refused(409, sig=stale))

    def test_refusals_name_what_was_wrong(self):
        self.assertIn("reason", self.refused(400, why="   "))
        self.assertIn("reason", self.refused(400, why=None))
        self.assertIn("over 200", self.refused(400, why="x" * 201))
        self.assertIn("who", self.refused(400, who="jake"))
        self.assertIn("not a row", self.refused(404, suite="room.nope"))
        self.assertIn("non-empty string", self.refused(400, sig=""))
        self.assertIn("true or false", self.refused(400, undo="yes"))
        self.assertIn("not dismissed", self.refused(409, undo=True, why=None))
        with self.assertRaises(RoomError):
            testboard.dismiss([], self.store, self.log)
        self.assertEqual(list(self.store.bucket(("event", testboard.EVENT))), [], "no refusal recorded anything")

    def test_a_second_dismissal_of_a_dismissed_row_is_refused_once_published(self):
        self.press()
        self.tb.pass_()
        self.assertIn("already dismissed", self.refused(409))

    def test_the_dismissal_is_a_room_event_and_a_second_board_over_the_same_store_sees_it(self):
        out = self.press()
        ev = self.store.events[out["event"]]
        self.assertEqual((ev["kind"], ev["meta"]["event"], ev["meta"]["tests_arc"], ev["meta"]["by"]), ("system", "test_dismissed", config.ROOM_ARC, "jake"))
        fresh = TestBoard(self.store, root=self.root)
        fresh.pass_()
        self.assertIn("dismissed", self.row())


if __name__ == "__main__":
    unittest.main()
