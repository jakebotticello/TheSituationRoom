"""Temp route: trash.move_temp stages idle test scratch from the daemon's own Temp root into trash/ and refuses everything else."""
import inspect
import os
import pathlib
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from room import config, resolve, trash


def junction(link, target):
    import _winapi
    _winapi.CreateJunction(str(target), str(link))


def age(path, seconds):
    """Back-date `path` and everything under it by `seconds` (dirs last, so adding nothing later moves them)."""
    then = time.time() - seconds
    for here, dirs, names in os.walk(path, topdown=False):
        for name in (*names, *dirs):
            os.utime(os.path.join(here, name), (then, then))
    os.utime(path, (then, then))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.repo = self.root / "repo"
        (self.repo / ".git").mkdir(parents=True)
        self.temp = self.root / "Temp"
        self.temp.mkdir()
        self.late = time.time() + 2 * trash.TEMP_QUIET_S      # "now", two quiet windows on: whatever a test just wrote is idle
        for patcher in (patch.object(resolve, "_homes", return_value=[]),
                        patch.object(config, "STATE", self.root / "state"),
                        patch.object(config, "CHAIRS_ROOT", self.root / "chairs")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def put(self, path, text="x"):
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def val(self, name="val-0123abcd"):
        self.put(self.temp / name / "a.txt", "abc")
        self.put(self.temp / name / "sub" / "b.txt", "defg")
        return self.temp / name

    def pad(self, seg="s", session="750527576050", name="bt-run1"):
        bt = self.temp / "claude" / seg / session / "scratchpad" / name
        self.put(bt / "a.txt", "abc")
        self.put(bt / "sub" / "b.txt", "defg")
        return bt

    def go(self, path, **kw):
        kw.setdefault("now", self.late)
        kw.setdefault("held", set())
        return trash.move_temp(str(path), project=self.repo, temp=self.temp, **kw)

    def refused(self, path, pattern, **kw):
        with self.assertRaisesRegex(trash.TrashError, pattern):
            self.go(path, **kw)
        self.assertTrue(pathlib.Path(path).exists())
        held = [p for p in (self.repo / "trash").iterdir() if p.name != ".gitignore"] if (self.repo / "trash").exists() else []
        self.assertEqual(held, [])


class Shapes(Base):
    def test_a_val_dir_is_staged_with_a_receipt_and_a_recount(self):
        src = self.val()
        out = self.go(src)
        self.assertFalse(src.exists())
        dest = pathlib.Path(out["destination"])
        self.assertEqual(dest.parent, (self.repo / "trash").resolve())
        self.assertEqual((dest / "sub" / "b.txt").read_text(encoding="utf-8"), "defg")
        self.assertEqual((out["files"], out["bytes"], out["recount"]), (2, 7, "match"))
        self.assertEqual(out["source"], resolve.real(str(src)))
        self.assertIn("newest_write", out)
        self.assertIn("retention stamp", out["note"])

    def test_both_live_scratchpad_layouts_are_staged(self):
        for seg, session in (("04b1439473d57837", "0829386d-60dd-4c89-99be-4cedf49335a1"), ("s", "750527576050")):
            with self.subTest(seg=seg):
                src = self.pad(seg, session)
                self.assertEqual(self.go(src)["recount"], "match")
                self.assertFalse(src.exists())

    def test_nothing_else_under_temp_is_a_source(self):
        pad = self.temp / "claude" / "a" / "b"
        for bad in (self.val("val-xyz"), self.val("val-0123"), self.val("foo"), self.val("valid-0123abcd"),
                    self.pad(name="scratch"), self.pad(name="bt-x") / "sub", self.pad("a b"), self.put(pad / "other" / "bt-x" / "f").parent,
                    self.put(pad.parent / "scratchpad" / "bt-x" / "f").parent, self.temp):
            with self.subTest(bad=str(bad)):
                self.refused(bad, "not a Temp delete shape")

    def test_a_sibling_of_temp_and_a_path_with_parent_traversal_are_refused(self):
        sibling = self.root / "Temp2" / "val-0123abcd"
        self.put(sibling / "a.txt")
        self.refused(sibling, "not a Temp delete shape")
        with self.assertRaisesRegex(trash.TrashError, "parent traversal"):
            self.go(str(self.temp / "foo" / ".." / "val-0123abcd"))

    def test_the_caller_brings_only_the_source_and_the_room_s_held_sessions(self):
        self.assertEqual(list(inspect.signature(trash.move_temp).parameters), ["source", "held", "project", "temp", "now"])
        self.assertEqual(trash.TEMP_QUIET_S, 3600)


@unittest.skipUnless(os.name == "nt", "junctions")
class Links(Base):
    def setUp(self):
        super().setUp()
        self.aim = self.root / "aim"
        self.put(self.aim / "keep.txt")

    def test_a_junction_as_the_source_inside_it_or_above_it_refuses_at_every_level(self):
        src = self.val()
        junction(src / "sub" / "j", self.aim)                                  # a descendant
        self.refused(src, "link, junction or special file")
        linked = self.temp / "val-aaaa1111"
        junction(linked, self.aim)                                             # the source itself
        self.refused(linked, "link or junction")
        self.assertTrue((self.aim / "keep.txt").exists())

    def test_an_ancestor_reparse_point_is_found_by_lstat_not_by_spelling(self):
        home = self.val()
        junction(self.root / "front", self.temp)                               # a spelling that reaches the same folder
        with self.assertRaisesRegex(trash.TrashError, "link or junction sits on the path"):
            trash._temp_chain(str(self.root / "front" / home.name))
        trash._temp_chain(str(home))                                           # the plain spelling passes

    def test_a_junction_in_the_pad_beside_the_source_is_never_entered(self):
        bt = self.pad()
        junction(bt.parent / "elsewhere", self.aim)                            # the pad's own link: skipped, not entered
        for n in range(10):
            self.put(self.aim / f"f{n}.txt")                                   # entered, these would pass the pad's cap
        with patch.object(trash, "TEMP_PAD_LIMIT", 5):
            self.assertEqual(self.go(bt)["recount"], "match")
        self.assertTrue((self.aim / "f9.txt").exists())


class Protected(Base):
    def test_a_git_a_config_surface_a_secret_and_an_oversized_folder_refuse(self):
        withgit = self.val()
        (withgit / "sub" / ".git").mkdir()
        self.refused(withgit, "\\.git")
        surface = self.val("val-0123abce")
        self.put(surface / "sub" / "settings.json")
        with patch.object(trash, "_config_surface_test", return_value=lambda p: p.endswith("/settings.json")):
            self.refused(surface, "config surface")
        big = self.val("val-0123abcf")
        with patch.object(trash, "CREATED_LIMIT", 2):
            self.refused(big, "more than 2 entries|too large")
        with patch.object(resolve.Roots, "holds_secret", return_value=True):
            self.refused(self.val("val-0123abd0"), "room secret")

    def test_another_volume_refuses_and_no_copy_is_tried(self):
        src = self.val()
        real = trash._lstat

        def other_volume(path):
            st = real(path)
            if os.path.normcase(str(path)) == os.path.normcase(resolve.real(str(self.repo))):
                fields = {n: getattr(st, n) for n in dir(st) if n.startswith("st_")}
                return SimpleNamespace(**{**fields, "st_dev": st.st_dev + 1})
            return st
        with patch.object(trash, "_lstat", other_volume), patch("shutil.copytree") as copy:
            self.refused(src, "another volume")
        copy.assert_not_called()


class Liveness(Base):
    def test_a_recent_write_refuses_a_val_dir_and_an_idle_one_stages(self):
        src = self.val()
        self.refused(src, "quiet window", now=time.time())
        age(src, 2 * trash.TEMP_QUIET_S)
        self.assertEqual(self.go(src, now=time.time())["recount"], "match")

    def test_a_recent_write_anywhere_in_the_pad_refuses_though_the_bt_dir_is_idle(self):
        bt = self.pad()
        age(bt.parent.parent, 2 * trash.TEMP_QUIET_S)
        self.put(bt.parent / "other" / "f.txt")                                # a live run's file beside the idle bt dir
        self.refused(bt, "quiet window", now=time.time())
        idle = self.pad(session="idle-session")
        age(idle.parent.parent, 2 * trash.TEMP_QUIET_S)
        self.assertEqual(self.go(idle, now=time.time())["recount"], "match")

    def test_a_held_session_and_unreadable_liveness_refuse_but_a_val_dir_needs_neither(self):
        bt = self.pad(session="Abc-123")
        self.refused(bt, "session the room holds", held={"abc-123"})
        self.refused(bt, "cannot be read", held=None)
        self.assertEqual(self.go(self.val(), held=None)["recount"], "match")

    def test_a_cap_hit_or_unreadable_pad_scan_refuses_with_a_reason(self):
        bt = self.pad()
        with patch.object(trash, "TEMP_PAD_LIMIT", 1):
            self.refused(bt, "too large")

        def broken(root, followlinks=False, onerror=None):
            onerror(OSError(5, "Access is denied", str(root)))
            return iter(())
        with patch.object(trash.os, "walk", broken):
            self.refused(bt, "cannot inspect")


    def test_staging_one_bt_dir_does_not_hold_back_its_idle_siblings(self):
        first = self.pad(name="bt-one")
        second = self.pad(name="bt-two")
        age(first.parent.parent, 2 * trash.TEMP_QUIET_S)
        self.assertEqual(self.go(first, now=time.time())["recount"], "match")   # the pad's own mtime is now fresh from the rename out
        self.assertEqual(self.go(second, now=time.time())["recount"], "match")
        self.assertFalse(first.exists() or second.exists())

    def test_the_numeric_layout_is_said_to_get_no_held_session_check(self):
        self.assertIn("s/<digits>", trash.TEMP_NOTE)
        self.assertIn("quiet window", trash.TEMP_NOTE)


class Receipt(Base):
    def test_an_unreadable_date_refuses_before_anything_moves(self):
        src = self.val()

        class Fake:
            @staticmethod
            def fromtimestamp(value):
                raise OverflowError("year out of range")
        with patch.object(trash.datetime, "datetime", Fake):
            self.refused(src, "nothing moved")

    def test_a_failed_rename_moves_nothing_and_says_the_mtime_was_refreshed(self):
        src = self.val()
        with patch.object(trash.os, "rename", side_effect=OSError("in use")):
            self.refused(src, "nothing moved, though the source's mtime was refreshed")

    def test_a_recount_that_differs_is_named_not_hidden(self):
        real = trash._scan

        def drift(root, limit, strict):
            out = real(root, limit, strict)
            return {**out, "files": out["files"] + 1} if "trash" in str(root) else out
        with patch.object(trash, "_scan", drift):
            out = self.go(self.val())
        self.assertTrue(out["recount"].startswith("MISMATCH"), out)

    def test_newest_write_is_the_pre_move_read_not_the_retention_stamp(self):
        import datetime
        src = self.val()
        age(src, 5 * 3600)
        out = self.go(src, now=time.time())
        self.assertLess(abs(datetime.datetime.fromisoformat(out["newest_write"]).timestamp() - (time.time() - 5 * 3600)), 120)


class Route(Base):
    def test_project_first_and_only_the_temp_root_routes(self):
        here = self.put(self.repo / "x" / "a.txt")
        route = lambda p, **kw: trash.is_temp_source(p, project=self.repo, temp=kw.get("temp", self.temp))   # noqa: E731
        self.assertFalse(route(str(here)))
        self.assertTrue(route(str(self.val())))
        self.assertTrue(route(str(self.temp / "anything")))          # the root routes; move_temp judges the shape
        for bad in (None, 5, "rel/path", ""):
            self.assertFalse(route(bad), bad)
        inside = self.repo / "tmp"
        (inside / "val-0123abcd").mkdir(parents=True)                # a Temp that sits inside the project: the project route keeps it
        self.assertFalse(route(str(inside / "val-0123abcd"), temp=inside))
        with self.assertRaisesRegex(trash.TrashError, "overlaps the project"):
            trash.move_temp(str(inside / "val-0123abcd"), project=self.repo, temp=inside, held=set(), now=self.late)


if __name__ == "__main__":
    unittest.main()
