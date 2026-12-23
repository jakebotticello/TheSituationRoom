"""room/chair_tmp.py (P23-269): a chair's own disposable temp root, outside every worktree, retired at the successor's ack and swept after 24 h.

    python -m unittest room.tests.test_chair_tmp
"""
import json
import os
import pathlib
import stat
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from room import chair_tmp

HOUR = 3600


def junction(link, target):
    done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    return done.returncode == 0 and os.path.lexists(link)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = pathlib.Path(tmp.name).resolve()
        self.chairs = self.top / "chairs"
        self.chairs.mkdir()
        self.outside = self.top / "outside"
        self.outside.mkdir()
        self.sentinel = self.outside / "sentinel.txt"
        self.sentinel.write_text("keep", encoding="utf-8")
        # seam_run routes TEMP into <repo>\_scratch\run_tmp (P23-265), so these fixtures sit under the repo's own .git: the room's
        # `.git above` guard would skip every root here. It is switched off for the fixtures; its own test stops this patch.
        self.git_guard = mock.patch.object(chair_tmp, "_git_above", lambda path: None)
        self.git_guard.start()
        self.addCleanup(self.git_guard.stop)

    def made(self, chair="engi3", generation=7):
        got = chair_tmp.prepare(self.chairs, chair, generation)
        self.assertIn("root", got, got)
        return pathlib.Path(got["root"])

    def read(self, root, name):
        return json.loads((root / name).read_text(encoding="utf-8"))

    def retired(self, chair="engi3", generation=7, quiet_hours=30):
        """A retired root whose newest write is `quiet_hours` old."""
        root = self.made(chair, generation)
        (root / "tmp" / "x.bin").write_bytes(b"x" * 100)
        self.assertTrue(chair_tmp.retire(self.chairs, chair, generation))
        old = time.time() - quiet_hours * HOUR
        for path in (root / "tmp" / "x.bin", root / "tmp", root / "OWNER.json", root / "DONE.json", root):
            os.utime(path, (old, old))
        return root


class Prepare(Base):
    def test_a_new_root_has_owner_tmp_and_the_three_variables(self):
        got = chair_tmp.prepare(self.chairs, "engi3", 7)
        root = pathlib.Path(got["root"])
        self.assertEqual(root, self.chairs / "engi3" / "work" / "tmp" / "g7")
        self.assertEqual(got["env"], {k: str(root / "tmp") for k in ("TEMP", "TMP", "TMPDIR")})
        self.assertTrue((root / "tmp").is_dir())
        owner = self.read(root, "OWNER.json")
        self.assertEqual((owner["chair"], owner["generation"]), ("engi3", 7))
        self.assertRegex(owner["nonce"], r"[0-9a-f]{32}")

    def test_a_launch_with_no_generation_is_g1(self):
        self.assertEqual(pathlib.Path(self.made("engi3", None)).name, "g1")

    def test_a_respawn_of_the_same_generation_reuses_its_root_and_nonce(self):
        root = self.made()
        nonce = self.read(root, "OWNER.json")["nonce"]
        (root / "tmp" / "keep.txt").write_text("x", encoding="utf-8")
        again = self.made()
        self.assertEqual((again, self.read(again, "OWNER.json")["nonce"]), (root, nonce))
        self.assertTrue((root / "tmp" / "keep.txt").exists())

    def test_a_respawn_whose_tmp_folder_was_removed_gets_it_back(self):
        root = self.made()
        shutil_rm(root / "tmp")
        self.assertFalse((root / "tmp").exists())
        again = self.made()
        self.assertEqual(again, root)
        self.assertTrue((root / "tmp").is_dir())

    def test_a_retired_root_is_never_reused(self):
        self.made()
        self.assertTrue(chair_tmp.retire(self.chairs, "engi3", 7))
        got = chair_tmp.prepare(self.chairs, "engi3", 7)
        self.assertIn("retired", got["skipped"])

    def test_a_foreign_folder_in_the_place_is_skipped_by_name(self):
        (self.chairs / "engi3" / "work" / "tmp" / "g7").mkdir(parents=True)
        self.assertIn("OWNER.json", chair_tmp.prepare(self.chairs, "engi3", 7)["skipped"])

    def test_a_git_folder_above_the_root_skips_by_name(self):
        self.git_guard.stop()                                         # the real guard, against a .git this test makes (the cleanup's stop is then a no-op)
        (self.top / ".git").mkdir()
        self.assertEqual(chair_tmp._git_above(self.chairs / "engi3" / "work"), self.top)
        got = chair_tmp.prepare(self.chairs, "engi3", 7)
        self.assertIn(str(self.top), got["skipped"])
        self.assertFalse((self.chairs / "engi3").exists())

    def test_bad_chair_and_generation_are_skipped_never_raised(self):
        for chair, gen in (("..", 1), ("a/b", 1), ("", 1), ("engi3", 0), ("engi3", True), ("engi3", "7"), ("engi3", 10 ** 7)):
            with self.subTest(chair=chair, gen=gen):
                self.assertIn("skipped", chair_tmp.prepare(self.chairs, chair, gen))

    @unittest.skipUnless(os.name == "nt", "directory junctions")
    def test_a_work_folder_that_is_a_junction_is_skipped_and_nothing_is_made_through_it(self):
        (self.chairs / "engi3").mkdir()
        self.assertTrue(junction(self.chairs / "engi3" / "work", self.outside))
        self.assertIn("link or junction", chair_tmp.prepare(self.chairs, "engi3", 7)["skipped"])
        self.assertEqual([p.name for p in self.outside.iterdir()], ["sentinel.txt"])


class Retire(Base):
    def test_retire_writes_done_once_with_the_same_nonce(self):
        root = self.made()
        self.assertTrue(chair_tmp.retire(self.chairs, "engi3", 7))
        done = self.read(root, "DONE.json")
        self.assertEqual((done["nonce"], done["outcome"]), (self.read(root, "OWNER.json")["nonce"], "retired"))
        first = (root / "DONE.json").read_bytes()
        self.assertTrue(chair_tmp.retire(self.chairs, "engi3", 7))
        self.assertEqual((root / "DONE.json").read_bytes(), first)

    def test_a_done_marker_that_is_not_valid_is_not_a_retirement(self):
        root = self.made()
        (root / "DONE.json").write_text("{", encoding="utf-8")
        self.assertFalse(chair_tmp.retire(self.chairs, "engi3", 7))
        (root / "DONE.json").unlink()
        (root / "DONE.json").mkdir()                                  # a folder of that name is not a marker either
        self.assertFalse(chair_tmp.retire(self.chairs, "engi3", 7))

    def test_a_chair_with_no_root_or_a_foreign_one_is_not_marked(self):
        self.assertFalse(chair_tmp.retire(self.chairs, "engi3", 7))
        (self.chairs / "engi3" / "work" / "tmp" / "g7").mkdir(parents=True)
        self.assertFalse(chair_tmp.retire(self.chairs, "engi3", 7))


class Sweep(Base):
    def test_a_retired_quiet_root_is_removed_with_an_honest_receipt(self):
        root = self.retired(quiet_hours=30)
        sizes = [p.stat().st_size for p in (root / "tmp" / "x.bin", root / "OWNER.json", root / "DONE.json")]  # the receipt counts the markers too
        removed, kept = chair_tmp.sweep(self.chairs)
        self.assertEqual((removed, kept), ([{"chair": "engi3", "generation": 7, "bytes": sum(sizes), "files": 3}], []))
        self.assertFalse(root.exists())

    def test_a_retired_root_with_a_recent_write_is_kept(self):
        root = self.retired(quiet_hours=1)
        removed, kept = chair_tmp.sweep(self.chairs)
        self.assertEqual(removed, [])
        self.assertIn("not yet quiet", kept[0]["why"])
        self.assertTrue(root.is_dir())

    def test_a_root_never_retired_is_never_touched_however_old(self):
        root = self.made()
        old = time.time() - 90 * HOUR
        os.utime(root / "OWNER.json", (old, old))
        removed, kept = chair_tmp.sweep(self.chairs, now=time.time() + 500 * HOUR)
        self.assertEqual(removed, [])
        self.assertIn("DONE.json", kept[0]["why"])
        self.assertTrue(root.is_dir())

    def test_a_done_marker_that_does_not_match_its_owner_keeps_the_root(self):
        def other_nonce(root):
            done = self.read(root, "DONE.json")
            (root / "DONE.json").write_text(json.dumps({**done, "nonce": "f" * 32}), encoding="utf-8")

        def other_chair(root):
            done = self.read(root, "DONE.json")
            (root / "DONE.json").write_text(json.dumps({**done, "chair": "someone"}), encoding="utf-8")

        def not_retired(root):
            done = self.read(root, "DONE.json")
            (root / "DONE.json").write_text(json.dumps({**done, "outcome": "green"}), encoding="utf-8")

        def future(root):
            done = self.read(root, "DONE.json")
            (root / "DONE.json").write_text(json.dumps({**done, "finished": int(time.time() + 50 * HOUR)}), encoding="utf-8")

        def oversize(root):
            (root / "DONE.json").write_text("x" * (chair_tmp.MARKER_MAX + 1), encoding="utf-8")

        def not_json(root):
            (root / "DONE.json").write_text("{", encoding="utf-8")

        def owner_other_generation(root):
            owner = self.read(root, "OWNER.json")
            (root / "OWNER.json").write_text(json.dumps({**owner, "generation": 8}), encoding="utf-8")

        for tamper in (other_nonce, other_chair, not_retired, future, oversize, not_json, owner_other_generation):
            with self.subTest(tamper=tamper.__name__):
                root = self.retired("engi3", 9)
                tamper(root)
                removed, kept = chair_tmp.sweep(self.chairs)
                self.assertEqual(removed, [])
                self.assertTrue(root.is_dir())
                shutil_rm(root)

    def test_one_bad_root_does_not_stop_the_good_one(self):
        bad = self.retired("engi3", 5)
        (bad / "DONE.json").write_text("{", encoding="utf-8")
        good = self.retired("engi3", 6)
        removed, kept = chair_tmp.sweep(self.chairs)
        self.assertEqual([r["generation"] for r in removed], [6])
        self.assertTrue(bad.is_dir() and not good.exists())

    def test_names_that_are_not_chairs_or_generations_are_left_alone(self):
        (self.chairs / "not a chair").mkdir()
        (self.chairs / "engi3" / "work" / "tmp" / "bt").mkdir(parents=True)
        (self.chairs / "engi3" / "work" / "tmp" / "g0").mkdir()
        self.assertEqual(chair_tmp.sweep(self.chairs), ([], []))

    @unittest.skipUnless(os.name == "nt", "directory junctions")
    def test_a_junction_inside_a_retired_root_keeps_the_root_and_the_target_untouched(self):
        root = self.retired()
        self.assertTrue(junction(root / "tmp" / "link", self.outside))
        removed, kept = chair_tmp.sweep(self.chairs)
        self.assertEqual(removed, [])
        self.assertIn("link", kept[0]["why"])
        self.assertEqual(self.sentinel.read_text(encoding="utf-8"), "keep")

    @unittest.skipUnless(os.name == "nt", "directory junctions")
    def test_a_generation_folder_that_is_a_junction_is_never_followed(self):
        real = self.retired()
        moved = self.top / "moved"
        real.rename(moved)
        self.assertTrue(junction(real, moved))
        removed, kept = chair_tmp.sweep(self.chairs)
        self.assertEqual(removed, [])
        self.assertTrue((moved / "OWNER.json").exists())

    def test_a_read_only_file_inside_does_not_stop_the_removal(self):
        root = self.retired()
        locked = root / "tmp" / "ro.txt"
        locked.write_text("x", encoding="utf-8")
        os.chmod(locked, stat.S_IREAD)
        old = time.time() - 30 * HOUR
        os.utime(locked, (old, old))
        removed, _ = chair_tmp.sweep(self.chairs)
        self.assertEqual(len(removed), 1)
        self.assertFalse(root.exists())

    def test_a_failed_delete_is_kept_and_named_never_reported_removed(self):
        root = self.retired()
        with mock.patch.object(chair_tmp.shutil, "rmtree", side_effect=PermissionError(5, "Access is denied")):
            removed, kept = chair_tmp.sweep(self.chairs)
        self.assertEqual(removed, [])
        self.assertTrue(root.is_dir() and kept)

    def test_every_payload_entry_goes_with_the_root_not_only_tmp(self):
        root = self.retired()
        (root / "bt" / "run1").mkdir(parents=True)
        (root / "bt" / "run1" / "y.txt").write_text("y", encoding="utf-8")
        (root / "stray.txt").write_text("z", encoding="utf-8")
        old = time.time() - 30 * HOUR
        for path in (root / "bt" / "run1" / "y.txt", root / "bt" / "run1", root / "bt", root / "stray.txt", root):
            os.utime(path, (old, old))
        removed, kept = chair_tmp.sweep(self.chairs)
        self.assertEqual((len(removed), kept), (1, []))
        self.assertFalse(root.exists())

    @unittest.skipUnless(os.name == "nt", "an open handle blocks a delete on Windows")
    def test_a_held_file_keeps_both_markers_and_a_later_pass_takes_the_root(self):
        root = self.retired()
        (root / "bt").mkdir()
        os.utime(root / "bt", (time.time() - 30 * HOUR,) * 2)
        os.utime(root, (time.time() - 30 * HOUR,) * 2)
        with open(root / "tmp" / "x.bin", "rb"):
            removed, kept = chair_tmp.sweep(self.chairs)
        self.assertEqual(removed, [])
        self.assertEqual(len(kept), 1)
        self.assertTrue((root / "OWNER.json").exists() and (root / "DONE.json").exists() and (root / "tmp" / "x.bin").exists())
        # a partial delete moved the folder's own write time, so the next pass waits out a fresh quiet window
        removed, kept = chair_tmp.sweep(self.chairs, now=time.time() + 30 * HOUR)
        self.assertEqual((len(removed), kept), (1, []))
        self.assertFalse(root.exists())

    def test_a_missing_chairs_folder_is_an_empty_sweep(self):
        self.assertEqual(chair_tmp.sweep(self.top / "nowhere"), ([], []))


def shutil_rm(root):
    import shutil
    shutil.rmtree(root, ignore_errors=True)


class Measure(Base):
    def test_measure_counts_bytes_files_and_reports_a_link_without_following_it(self):
        root = self.made()
        (root / "tmp" / "a.bin").write_bytes(b"x" * 10)
        if os.name == "nt":
            self.assertTrue(junction(root / "tmp" / "link", self.outside))
        got = chair_tmp.measure(root)
        self.assertEqual((got["bytes"], got["files"]), (10 + len((root / "OWNER.json").read_bytes()), 2))
        self.assertEqual(got["links"], 1 if os.name == "nt" else 0)


    def test_a_root_that_is_not_there_walks_nothing_and_reports_a_link(self):
        got = chair_tmp.measure(self.chairs / "engi3" / "work" / "tmp" / "g7")
        self.assertEqual((got["bytes"], got["files"], got["links"]), (0, 0, 1))

    def test_chain_false_checks_only_the_folders_own_top_and_describe_says_a_place_in_one_line(self):
        folder = self.top / "pad"
        folder.mkdir()
        (folder / "a.bin").write_bytes(b"x" * 7)
        got = chair_tmp.measure(folder, chain=False)
        self.assertEqual((got["bytes"], got["files"], got["links"]), (7, 1, 0))
        self.assertEqual(chair_tmp.measure(self.top / "missing", chain=False)["links"], 1)
        line = chair_tmp.describe({"kind": "pad", "path": str(folder), **got, "links": 2})
        self.assertEqual(line.count("\n"), 0)
        self.assertIn(f"pad {folder} · 7 B in 1 files · newest ", line)
        self.assertTrue(line.endswith(", 2 link(s) not followed"))
        self.assertEqual(chair_tmp.size_text(3 * 1024 * 1024), "3.0 MB")

    @unittest.skipUnless(os.name == "nt", "directory junctions")
    def test_a_junction_anywhere_up_the_chain_walks_nothing(self):
        root = self.made()
        (root / "tmp" / "a.bin").write_bytes(b"x" * 10)
        for name, hop in (("chair", self.chairs / "engi3"), ("work", self.chairs / "engi3" / "work"),
                          ("tmp", self.chairs / "engi3" / "work" / "tmp")):
            with self.subTest(hop=name):
                moved = self.top / f"moved_{name}"
                hop.rename(moved)
                try:
                    self.assertTrue(junction(hop, moved))
                    got = chair_tmp.measure(root)
                    self.assertEqual((got["files"], got["links"]), (0, 1))
                finally:
                    if os.path.lexists(hop):
                        os.rmdir(hop)                                   # the junction only, never its target
                    moved.rename(hop)


class BasetempTarget(Base):
    def test_only_a_child_of_bt_in_the_chairs_own_root_passes(self):
        root = self.made()
        bt = root / "bt"
        bt.mkdir()
        ok = (str(bt / "run1"), str(bt / "run1" / "deep"), str(bt / "a_b-C"))
        for path in ok:
            with self.subTest(ok=path):
                self.assertTrue(chair_tmp.inside_bt(path, self.chairs, "engi3", 7))
        no = (str(root), str(root / "tmp"), str(root / "OWNER.json"), str(bt), str(root / "bt2" / "x"), str(root / "tmp" / "bt" / "x"),
              str(self.chairs / "other" / "work" / "tmp" / "g7" / "bt" / "x"), str(self.chairs / "engi3" / "work" / "tmp" / "g8" / "bt" / "x"),
              str(self.outside), "bt/run1", "", None, str(bt / "bad name"), str(bt / ".." / "OWNER.json"))
        for path in no:
            with self.subTest(refused=path):
                self.assertFalse(chair_tmp.inside_bt(path, self.chairs, "engi3", 7))

    @unittest.skipUnless(os.name == "nt", "directory junctions")
    def test_a_child_of_bt_that_is_a_junction_leaving_the_root_fails_closed(self):
        root = self.made()
        (root / "bt").mkdir()
        self.assertTrue(junction(root / "bt" / "run1", self.outside))
        self.assertFalse(chair_tmp.inside_bt(str(root / "bt" / "run1"), self.chairs, "engi3", 7))


if __name__ == "__main__":
    unittest.main()
