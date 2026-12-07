"""Outside review 10-2, A1 and A2: state is published only after it is on disk, and a JSON store hands out detached data.

    python -m unittest room.tests.test_persist_publish
"""
import json
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

from room import huddle, jsonstore, roomconfig, seating
from room.roomconfig import Chair, RoomConfig


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        jsonstore._cache.clear()

    def bytes_of(self, path):
        return pathlib.Path(path).read_bytes()


class SeatingPublish(Base):
    """A1: a failed save leaves every observable thing at its pre-state, and the next valid change still publishes."""

    def setUp(self):
        super().setUp()
        self.path = self.dir / "seating.json"
        self.s = seating.Seating(self.path, chairs=("c1",))
        self.s.record({"chair": "c1", "session_id": "s1", "at": 1.0, "generation": 1})
        self.before, self.disk = self.s.last("c1"), self.bytes_of(self.path)

    def failures(self):
        """The two ways a save fails: the write into the temp file, and the replace onto the state file."""
        return (("write", mock.patch.object(seating.json, "dump", side_effect=OSError("disk full"))),
                ("replace", mock.patch.object(seating.os, "replace", side_effect=OSError("disk full"))))

    def test_a_failed_record_changes_nothing_and_the_next_one_publishes(self):
        for how, failure in self.failures():
            with self.subTest(how=how), failure, self.assertRaises(OSError):
                self.s.record({"chair": "c1", "session_id": "s2", "at": 2.0, "generation": 2})
            self.assertEqual((self.s.last("c1"), self.bytes_of(self.path)), (self.before, self.disk), how)
        self.s.record({"chair": "c1", "session_id": "s2", "at": 2.0, "generation": 2})
        self.assertEqual(seating.generation_of(self.s.last("c1")), 2)

    def test_a_failed_update_changes_nothing_and_the_next_one_publishes(self):
        for how, failure in self.failures():
            with self.subTest(how=how), failure, self.assertRaises(OSError):
                self.s.update("c1", stopping={"claim": "k"})
            self.assertEqual((self.s.last("c1"), self.bytes_of(self.path)), (self.before, self.disk), how)
        self.assertEqual(self.s.update("c1", stopping={"claim": "k"})["stopping"], {"claim": "k"})
        self.assertEqual(self.s.last("c1")["stopping"], {"claim": "k"})

    def test_a_failed_update_of_a_chair_with_no_row_leaves_it_with_none(self):
        for how, failure in self.failures():
            with self.subTest(how=how), failure, self.assertRaises(OSError):
                self.s.update("c2", hold={"why": "x"})
            self.assertIsNone(self.s.last("c2"), how)

    def test_the_held_pane_migration_and_generation_high_survive_a_failed_then_a_good_record(self):
        carried = {"hold": {"h": 1}, "retired": {"r": 1}, "migration": {"m": 1}, "generation_high": 5}
        self.s.update("c1", **carried)
        held, disk = self.s.last("c1"), self.bytes_of(self.path)
        for how, failure in self.failures():
            with self.subTest(how=how), failure, self.assertRaises(OSError):
                self.s.record({"chair": "c1", "session_id": "s2", "at": 2.0, "generation": 2})
            self.assertEqual((self.s.last("c1"), self.bytes_of(self.path)), (held, disk), how)
        row = self.s.record({"chair": "c1", "session_id": "s2", "at": 2.0, "generation": 2})
        self.assertEqual({k: row[k] for k in carried}, carried)


class JsonStore(Base):
    """A2: nested data is detached both ways, a failed write moves neither file nor cache, and updates serialize."""

    def setUp(self):
        super().setUp()
        self.path = self.dir / "store.json"
        jsonstore.write_atomic(self.path, {"a": {"members": ["x", "y"]}})

    def test_a_caller_mutating_nested_data_cannot_change_the_cache(self):
        for _ in range(2):                                    # the first load fills the cache, the second hits it
            got = jsonstore.load(self.path)
            got["a"]["members"].append("z")
            got["b"] = 1
        self.assertEqual(jsonstore.load(self.path), {"a": {"members": ["x", "y"]}})

    def test_a_failed_update_leaves_the_file_and_the_cache_alone(self):
        jsonstore.load(self.path)
        disk = self.bytes_of(self.path)
        for how, failure in (("write", mock.patch.object(jsonstore.json, "dump", side_effect=OSError("disk full"))),
                             ("replace", mock.patch.object(jsonstore.os, "replace", side_effect=OSError("disk full")))):
            with self.subTest(how=how), failure, self.assertRaises(OSError):
                jsonstore.update(self.path, lambda t: t["a"]["members"].remove("x"))
            self.assertEqual((jsonstore.load(self.path), self.bytes_of(self.path)),
                             ({"a": {"members": ["x", "y"]}}, disk), how)

    def test_a_raising_edit_writes_nothing_and_false_skips_the_write(self):
        disk = self.bytes_of(self.path)
        with self.assertRaises(KeyError):
            jsonstore.update(self.path, lambda t: t["nope"])
        with mock.patch.object(jsonstore.os, "replace", side_effect=AssertionError("no write expected")):
            self.assertEqual(jsonstore.update(self.path, lambda t: False), {"a": {"members": ["x", "y"]}})
        self.assertEqual(self.bytes_of(self.path), disk)

    def test_concurrent_updates_all_land(self):
        def add(i):
            jsonstore.update(self.path, lambda t: t.update({f"k{i}": i}))
        threads = [threading.Thread(target=add, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual({k for k in jsonstore.load(self.path) if k.startswith("k")}, {f"k{i}" for i in range(12)})


class HuddleStore(Base):
    """A2's own probe: a huddle update whose write fails leaves the cache and the disk equal."""

    def setUp(self):
        super().setUp()
        self.path = self.dir / "huddle.json"
        was = roomconfig.freeze(RoomConfig(chairs={c: Chair("claude", roles=("ENG",), arc="arc") for c in ("cc1", "cc2")}))
        self.addCleanup(roomconfig.freeze, was)
        huddle.set_members("arc", ["cc1", "cc2"], self.path)

    def test_a_failed_removal_leaves_both_members_in_the_cache_and_on_disk(self):
        disk = self.bytes_of(self.path)
        with mock.patch.object(jsonstore.os, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            huddle.drop("cc2", self.path)
        self.assertEqual((huddle.members("arc", self.path), self.bytes_of(self.path)), (["cc1", "cc2"], disk))
        self.assertEqual(huddle.drop("cc2", self.path), ["arc"])
        self.assertEqual(huddle.members("arc", self.path), ["cc1"])
        self.assertEqual(json.loads(self.bytes_of(self.path)), {"arc": {"members": ["cc1"]}})

    def test_a_drop_of_a_non_member_writes_nothing(self):
        with mock.patch.object(jsonstore.os, "replace", side_effect=AssertionError("no write expected")):
            self.assertEqual(huddle.drop("cc9", self.path), [])


if __name__ == "__main__":
    unittest.main()
