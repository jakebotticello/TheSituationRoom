"""room/disk_watch.py: the P36-16 disk reading."""
import os
import pathlib
import tempfile
import unittest
from types import SimpleNamespace

try:
    import _winapi
except ImportError:
    _winapi = None

from room import disk_watch, registry, steward_watch
from room.disk_watch import DiskCheck, Limits, GB


def put(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def row(project, home):
    return {"project_dir": str(project), "room_home": str(home)}


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name).resolve()
        self.t = [1000.0]
        self.free = 10 * GB

    def check(self, rows, limits=Limits(), **kw):
        return DiskCheck(limits=limits, load=lambda: rows, now=lambda: self.t[0],
                         usage=lambda p: SimpleNamespace(free=self.free), **kw)

    def measure(self, reading, key):
        return next(m for m in reading.measures if m.key == key)


class Trees(Rig):
    def test_rows_sharing_a_project_dir_are_one_tree(self):
        proj = self.dir / "p"
        rows = {"a": row(proj, self.dir / "ha"), "b": row(proj, self.dir / "hb")}
        got = disk_watch.trees(rows)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].rooms, ("a", "b"))
        self.assertEqual(len(got[0].roots), 3)

    def test_a_home_nested_in_its_project_is_walked_once(self):
        proj = self.dir / "p"
        got = disk_watch.trees({"a": row(proj, proj / "room")})
        self.assertEqual(got[0].roots, (str(proj),))

    def test_separate_projects_stay_separate(self):
        rows = {"a": row(self.dir / "p1", self.dir / "h1"), "b": row(self.dir / "p2", self.dir / "h2")}
        self.assertEqual([t.name for t in disk_watch.trees(rows)], ["a", "b"])

    def test_a_chain_of_nesting_merges_groups(self):
        rows = {"a": row(self.dir / "p1", self.dir / "h1"), "b": row(self.dir / "p2", self.dir / "h2"),
                "c": row(self.dir / "p1" / "sub", self.dir / "h2" / "x")}
        got = disk_watch.trees(rows)
        self.assertEqual(len(got), 1)
        self.assertEqual(set(got[0].rooms), {"a", "b", "c"})


class Walk(Rig):
    def test_sums_project_and_home_including_scratch_and_trash(self):
        proj, home = self.dir / "p", self.dir / "h"
        put(proj / "_scratch" / "wt" / "f", 300)
        put(proj / "trash" / "g", 200)
        put(proj / "top.txt", 50)
        put(home / "state" / "tok", 40)
        r = self.check({"a": row(proj, home)}).run()
        self.assertEqual(self.measure(r, "disk:a:size").value, 590)
        self.assertEqual(r.trees["a"].unreadable, 0)

    def test_top_folders_rank_and_files_at_the_root_are_not_a_folder(self):
        proj = self.dir / "p"
        put(proj / "big" / "f", 900)
        put(proj / "small" / "f", 10)
        put(proj / "loose", 5000)
        w = self.check({"a": row(proj, self.dir / "h")}).run().trees["a"]
        self.assertEqual([n for n, _ in w.top], ["big", "small"])

    def test_nothing_below_state_is_named(self):
        proj, home = self.dir / "p", self.dir / "h"
        put(home / "state" / "secret-name.key", 700)
        put(home / "state" / "deep" / "other-secret.token", 100)
        put(proj / "src" / "a", 1)
        r = self.check({"a": row(proj, home)}).run()
        text = repr(r)
        for leaked in ("secret-name", "other-secret", "deep"):
            self.assertNotIn(leaked, text)
        self.assertIn(("state", 800), r.trees["a"].top)

    def test_a_symlink_or_junction_is_not_followed(self):
        proj, outside = self.dir / "p", self.dir / "outside"
        put(outside / "huge", 5000)
        put(proj / "f", 10)
        try:
            os.symlink(outside, proj / "link", target_is_directory=True)
        except OSError:
            self.skipTest("symlinks not permitted here")
        self.assertEqual(self.measure(self.check({"a": row(proj, self.dir / "h")}).run(), "disk:a:size").value, 10)

    @unittest.skipUnless(hasattr(_winapi, "CreateJunction"), "junctions are Windows-only")
    def test_a_junction_is_not_followed(self):
        proj, outside = self.dir / "p", self.dir / "outside"
        put(outside / "huge", 5000)
        put(proj / "f", 10)
        _winapi.CreateJunction(str(outside), str(proj / "junc"))
        self.assertEqual(self.measure(self.check({"a": row(proj, self.dir / "h")}).run(), "disk:a:size").value, 10)

    def test_an_unlistable_folder_is_counted_not_fatal(self):
        proj = self.dir / "p"
        put(proj / "ok" / "f", 7)
        (proj / "bad").mkdir()
        (self.dir / "h").mkdir()
        real = os.scandir

        def scandir(path):
            if str(path).endswith("bad"):
                raise PermissionError(path)
            return real(path)

        r = self.check({"a": row(proj, self.dir / "h")}, scandir=scandir).run()
        self.assertEqual(self.measure(r, "disk:a:size").value, 7)
        self.assertEqual(r.trees["a"].unreadable, 1)

    def test_a_missing_home_reads_as_unreadable_not_an_error(self):
        proj = self.dir / "p"
        put(proj / "f", 3)
        r = self.check({"a": row(proj, self.dir / "nohome")}).run()
        self.assertEqual(self.measure(r, "disk:a:size").value, 3)
        self.assertEqual(r.trees["a"].unreadable, 1)


class Measures(Rig):
    def test_every_key_reports_with_its_threshold_crossed_or_not(self):
        proj = self.dir / "p"
        put(proj / "f", 100)
        lim = Limits(tree_bytes=50, growth_bytes=10, drive_free_bytes=20 * GB)
        r = self.check({"a": row(proj, self.dir / "h")}, lim).run()
        size = self.measure(r, "disk:a:size")
        self.assertEqual((size.value, size.threshold), (100, 50))
        self.assertIn("a: ", size.detail)
        drive = [m for m in r.measures if m.kind == "drive"]
        self.assertEqual(len(drive), 1)
        self.assertEqual((drive[0].value, drive[0].threshold), (10 * GB, 20 * GB))
        self.assertIn(" free 10.0 GB (floor 20.0 GB)", drive[0].detail)

    def test_growth_is_zero_without_a_baseline_then_the_gain_in_the_window(self):
        proj = self.dir / "p"
        put(proj / "f", 100)
        c = self.check({"a": row(proj, self.dir / "h")})
        self.assertEqual(self.measure(c.run(), "disk:a:growth").value, 0)
        put(proj / "g", 400)
        self.t[0] += 3600
        self.assertEqual(self.measure(c.run(), "disk:a:growth").value, 400)

    def test_a_read_between_polls_keeps_the_baseline(self):
        proj = self.dir / "p"
        put(proj / "f", 100)
        c = self.check({"a": row(proj, self.dir / "h")})
        c.run()
        put(proj / "g", 400)
        self.t[0] += 600
        self.assertEqual(self.measure(c.run(), "disk:a:growth").value, 400)
        self.t[0] += 3000
        self.assertEqual(self.measure(c.run(), "disk:a:growth").value, 400)

    def test_a_baseline_older_than_the_window_is_dropped(self):
        proj = self.dir / "p"
        put(proj / "f", 100)
        c = self.check({"a": row(proj, self.dir / "h")})
        c.run()
        put(proj / "g", 400)
        self.t[0] += disk_watch.WINDOW_S + 1
        self.assertEqual(self.measure(c.run(), "disk:a:growth").value, 0)

    def test_shrinking_is_not_growth(self):
        proj = self.dir / "p"
        put(proj / "f", 100)
        c = self.check({"a": row(proj, self.dir / "h")})
        c.run()
        (proj / "f").unlink()
        self.t[0] += 60
        self.assertEqual(self.measure(c.run(), "disk:a:growth").value, 0)

    def test_a_limits_override_serves_a_zero_threshold_probe(self):
        proj = self.dir / "p"
        put(proj / "f", 1)
        r = self.check({"a": row(proj, self.dir / "h")}).run(Limits(0, 0, 0))
        self.assertTrue(all(m.threshold == 0 for m in r.measures))

    def test_readings_are_steward_watch_rows_and_only_a_drive_breaches_low(self):
        proj = self.dir / "p"
        put(proj / "f", 100)
        got = self.check({"a": row(proj, self.dir / "h")}).readings()
        self.assertTrue(all(isinstance(r, steward_watch.Reading) for r in got))
        self.assertEqual({r.key.rsplit(":", 1)[-1] if r.key.startswith("disk:a:") else "drive": r.below for r in got},
                         {"size": False, "growth": False, "drive": True})

    def test_the_default_load_reads_an_absent_registry_as_no_rooms_and_a_corrupt_one_raises(self):
        """P56-11: on a fresh machine (no rooms.json) the survey has no rooms to count; a file that is there and will not read still raises."""
        self.assertIs(DiskCheck().load, registry.listing)
        self.assertEqual(registry.listing(self.dir / "none" / "rooms.json"), {})
        bad = self.dir / "rooms.json"
        bad.write_text("{not json", encoding="utf-8")
        with self.assertRaises(registry.RegistryError):
            registry.listing(bad)

    def test_a_registry_that_will_not_load_raises(self):
        def load():
            raise RuntimeError("rooms.json missing")
        with self.assertRaises(RuntimeError):
            DiskCheck(load=load).run()


if __name__ == "__main__":
    unittest.main()
