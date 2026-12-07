"""P21-5: the universal canon snapshot store, the room's local copy and the apply CLI (isolated modules)."""

import io
import json
import os
import pathlib
import tempfile
import unittest
from contextlib import redirect_stdout

from room import universal_apply, universal_local, universal_snapshot as snap
from room.tests import universal_fixture
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule

MANIFEST = json.dumps({"manifest_version": 1, "files": {}}).encode()


def bodies(**over):
    out = {"OWNER-RULES.md": b"rules v1\n", "The_Governor.md": b"gov v1\n", "BOOT.md": b"boot\n", snap.MANIFEST: MANIFEST}
    out.update(over)
    return {k: v for k, v in out.items() if v is not None}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.root = self.dir / "machine"

    def source(self, **over):
        src = self.dir / "src"
        src.mkdir(exist_ok=True)
        for name, data in bodies(**over).items():
            (src / name).write_bytes(data)
        return src


class Snapshot(Base):
    def test_publish_makes_one_whole_verified_version_and_selects_it(self):
        table = snap.publish(self.root, bodies(), "src", "2026-10-18T00:00:00Z")
        got = snap.current(self.root)
        self.assertEqual((got["id"], got["table"]), (table["id"], table))
        self.assertEqual(sorted(f["name"] for f in table["files"]), sorted(bodies()))
        self.assertEqual({e.name for e in os.scandir(self.root / table["id"])}, {*bodies(), snap.TABLE})
        self.assertEqual({e.name for e in os.scandir(self.root)}, {table["id"], snap.POINTER}, "no stage left behind")

    def test_the_id_is_the_content_so_the_same_bytes_are_one_version_and_a_change_is_a_new_one(self):
        a = snap.publish(self.root, bodies(), "src", "t1")
        again = snap.publish(self.root, bodies(), "other source", "t2")
        self.assertEqual(again["id"], a["id"])
        self.assertEqual(again["applied_utc"], "t1", "an existing version is verified and reselected, never rewritten")
        b = snap.publish(self.root, bodies(**{"The_Governor.md": b"gov v2\n"}), "src", "t3")
        self.assertNotEqual(b["id"], a["id"])
        self.assertEqual(snap.current(self.root)["id"], b["id"])
        snap.verify(self.root / a["id"])                                   # the old version stays whole

    def test_a_missing_empty_or_badly_shaped_set_refuses_by_name(self):
        for label, over, text in (("no rules", {"OWNER-RULES.md": None}, "OWNER-RULES.md is missing"),
                                  ("no governor", {"The_Governor.md": None}, "The_Governor.md is missing"),
                                  ("no manifest", {snap.MANIFEST: None}, snap.MANIFEST),
                                  ("empty body", {"The_Governor.md": b""}, "empty"),
                                  ("manifest not json", {snap.MANIFEST: b"{"}, "not JSON"),
                                  ("manifest wrong shape", {snap.MANIFEST: b"[]"}, "filer's shape"),
                                  ("bad name", {"..md": b"x"}, "not a snapshot file name"),
                                  ("space in name", {"a b.md": b"x"}, "not a snapshot file name")):
            with self.subTest(label), self.assertRaisesRegex(snap.SnapshotError, text):
                snap.publish(self.root / label.replace(" ", "_"), bodies(**over), "src", "t")

    def test_the_mandatory_bodies_are_the_configured_list_not_two_fixed_names(self):
        universal_fixture.use(self, ("House_Rules.md", "How_We_Work.md"))
        mine = {"House_Rules.md": b"r\n", "How_We_Work.md": b"w\n", snap.MANIFEST: MANIFEST}
        snap.publish(self.root / "mine", mine, "src", "t")                       # her two files are enough: the owner names are not required
        short = {name: data for name, data in mine.items() if name != "How_We_Work.md"}
        with self.assertRaisesRegex(snap.SnapshotError, "How_We_Work.md is missing"):
            snap.publish(self.root / "short", short, "src", "t")
        with self.assertRaisesRegex(snap.SnapshotError, "House_Rules.md is missing"):
            snap.publish(self.root / "owner", bodies(), "src", "t")               # the control: the owner pair does not satisfy her list

    def test_an_empty_list_refuses_by_name(self):
        universal_fixture.use(self, ())
        with self.assertRaisesRegex(snap.SnapshotError, "no universal docs are configured"):
            snap.publish(self.root / "none", bodies(), "src", "t")

    def test_collect_takes_top_level_md_and_the_manifest_only(self):
        src = self.source(**{"Extra.txt": b"no"})
        (src / "changelog").mkdir()
        (src / "changelog" / "x.md").write_bytes(b"inside")
        self.assertEqual(set(snap.collect(src)), set(bodies()))
        with self.assertRaises(snap.SnapshotError):
            snap.collect(self.dir / "missing")
        (src / "OWNER-RULES.md").write_bytes(b"")
        with self.assertRaisesRegex(snap.SnapshotError, "empty"):
            snap.collect(src)

    def test_verify_refuses_every_way_a_version_can_be_damaged(self):
        def fresh(name):
            root = self.dir / name
            return root, root / snap.publish(root, bodies(), "src", "t")["id"]

        root, v = fresh("flip")
        (v / "BOOT.md").write_bytes(b"booT\n")
        with self.assertRaisesRegex(snap.SnapshotError, "BOOT.md.*does not match"):
            snap.verify(v)
        root, v = fresh("resize")
        (v / "BOOT.md").write_bytes(b"boot\nmore")
        with self.assertRaisesRegex(snap.SnapshotError, "does not match"):
            snap.verify(v)
        root, v = fresh("extra")
        (v / "Added.md").write_bytes(b"x")
        with self.assertRaisesRegex(snap.SnapshotError, "extra \\['Added.md'\\]"):
            snap.verify(v)
        root, v = fresh("gone")
        (v / "BOOT.md").unlink()
        with self.assertRaisesRegex(snap.SnapshotError, "missing \\['BOOT.md'\\]"):
            snap.verify(v)
        root, v = fresh("table")
        table = json.loads((v / snap.TABLE).read_text("utf-8"))
        table["files"][0]["name"] = "Renamed.md"
        (v / snap.TABLE).write_text(json.dumps(table), "utf-8")
        with self.assertRaises(snap.SnapshotError):
            snap.verify(v)
        root, v = fresh("id")
        table = json.loads((v / snap.TABLE).read_text("utf-8"))
        table["id"] = "0" * 16
        (v / snap.TABLE).write_text(json.dumps(table), "utf-8")
        with self.assertRaisesRegex(snap.SnapshotError, "id is not the hash"):
            snap.verify(v)
        root, v = fresh("dirname")
        moved = root / ("1" * 16)
        v.rename(moved)
        with self.assertRaisesRegex(snap.SnapshotError, "not its folder name"):
            snap.verify(moved)
        root, v = fresh("subdir")
        (v / "sub").mkdir()
        with self.assertRaisesRegex(snap.SnapshotError, "extra \\['sub'\\]"):
            snap.verify(v)

    def test_a_publish_over_a_damaged_existing_version_refuses_and_leaves_it(self):
        table = snap.publish(self.root, bodies(), "src", "t")
        (self.root / table["id"] / "BOOT.md").write_bytes(b"damaged")
        with self.assertRaises(snap.SnapshotError):
            snap.publish(self.root, bodies(), "src", "t")
        self.assertEqual((self.root / table["id"] / "BOOT.md").read_bytes(), b"damaged")

    def test_a_failure_while_staging_leaves_no_version_and_the_old_pointer(self):
        old = snap.publish(self.root, bodies(), "src", "t")
        real = snap.verify
        def boom(folder, check_name=True):
            if not check_name:
                raise snap.SnapshotError("stage broke")
            return real(folder, check_name)
        snap.verify = boom
        try:
            with self.assertRaisesRegex(snap.SnapshotError, "stage broke"):
                snap.publish(self.root, bodies(**{"The_Governor.md": b"gov v2\n"}), "src", "t")
        finally:
            snap.verify = real
        self.assertEqual({e.name for e in os.scandir(self.root)}, {old["id"], snap.POINTER})
        self.assertEqual(snap.current(self.root)["id"], old["id"])

    def test_current_refuses_a_missing_or_bad_pointer(self):
        with self.assertRaises(snap.SnapshotError):
            snap.current(self.root)
        snap.publish(self.root, bodies(), "src", "t")
        (self.root / snap.POINTER).write_text("../x\n", "ascii")
        with self.assertRaisesRegex(snap.SnapshotError, "not one snapshot id"):
            snap.current(self.root)


class Local(Base):
    def setUp(self):
        super().setUp()
        self.home = self.dir / "room_home"
        snap.publish(self.root, bodies(), "src", "2026-10-18T00:00:00Z")

    def test_sync_copies_one_whole_verified_snapshot_and_boot_reads_only_the_copy(self):
        table = universal_local.sync(self.home, lambda: universal_local.machine_fetch(self.root))
        info = universal_local.local(self.home)
        self.assertEqual(info["id"], table["id"])
        self.assertEqual((pathlib.Path(info["dir"]) / "OWNER-RULES.md").read_bytes(), b"rules v1\n")
        # the machine store disappearing changes nothing for the room: switchboard down
        for e in list(os.scandir(self.root)):
            if e.is_dir():
                for f in os.scandir(e.path):
                    os.unlink(f.path)
                os.rmdir(e.path)
        self.assertEqual(universal_local.local(self.home)["id"], table["id"])
        self.assertIn("Freshness unknown", universal_local.freshness(info))
        self.assertIn(table["id"], universal_local.freshness(info))

    def test_sync_refuses_a_fetch_that_is_not_what_its_table_says_and_keeps_the_previous_copy(self):
        good = universal_local.sync(self.home, lambda: universal_local.machine_fetch(self.root))
        table, got = universal_local.machine_fetch(self.root)
        tampered = dict(got, **{"BOOT.md": b"changed"})
        for label, fetch, text in (("body", lambda: (table, tampered), "does not match the fetched table"),
                                   ("set", lambda: (table, {k: v for k, v in got.items() if k != "BOOT.md"}), "are not the table's"),
                                   ("id", lambda: (dict(table, id="f" * 16), got), "not the hash of its table"),
                                   ("shape", lambda: (None, got), "did not return")):
            with self.subTest(label), self.assertRaisesRegex(snap.SnapshotError, text):
                universal_local.sync(self.home, fetch)
        self.assertEqual(universal_local.local(self.home)["id"], good["id"])

    def test_a_copy_that_was_altered_after_sync_refuses_at_the_next_read(self):
        universal_local.sync(self.home, lambda: universal_local.machine_fetch(self.root))
        info = universal_local.local(self.home)
        (pathlib.Path(info["dir"]) / "The_Governor.md").write_bytes(b"not the governor")
        with self.assertRaisesRegex(snap.SnapshotError, "does not match"):
            universal_local.local(self.home)

    def test_no_copy_refuses_and_nothing_is_substituted(self):
        with self.assertRaises(snap.SnapshotError):
            universal_local.local(self.home)


class Apply(Base):
    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = universal_apply.main(list(argv))
        return code, out.getvalue()

    def test_apply_publishes_the_source_whole_and_syncs_a_room_copy(self):
        src, home = self.source(), self.dir / "home"
        code, text = self.run_cli(str(src), "--root", str(self.root), "--room-home", str(home))
        self.assertEqual(code, 0, text)
        self.assertIn("4 files", text)
        self.assertIn("room copy synced", text)
        self.assertEqual(snap.current(self.root)["id"], universal_local.local(home)["id"])
        for table in (snap.current(self.root)["table"], universal_local.local(home)["table"]):
            self.assertEqual(table["source"], universal_apply.SOURCE_LABEL)         # served to rooms: a label, never the source's machine path
            self.assertNotIn(str(src), json.dumps(table))

    def test_apply_exits_one_naming_the_refusal_and_selects_nothing(self):
        src = self.source(**{"OWNER-RULES.md": None})
        code, text = self.run_cli(str(src), "--root", str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("refused", text)
        self.assertIn("OWNER-RULES.md is missing", text)
        self.assertFalse((self.root / snap.POINTER).exists())

    def test_a_second_apply_of_a_changed_source_is_a_new_whole_version(self):
        src = self.source()
        self.run_cli(str(src), "--root", str(self.root))
        first = snap.current(self.root)["id"]
        (src / "BOOT.md").write_bytes(b"boot v2\n")
        self.run_cli(str(src), "--root", str(self.root))
        self.assertNotEqual(snap.current(self.root)["id"], first)
        snap.verify(self.root / first)


if __name__ == "__main__":
    unittest.main()
