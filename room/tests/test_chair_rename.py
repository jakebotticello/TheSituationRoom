"""The Steward room's chair-rename migration (room/chair_rename.py): every persisted store keyed by chair moves `oc` to `stew`,
marker first and marker last, each step idempotent, and a crash after any step reruns to the same end.

    python -m unittest room.tests.test_chair_rename
"""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import chair_rename, jsonstore

LAYOUT = {"name": "home", "windows": [{"name": "room", "chairs": ["revw", "oc"]}], "cockpit": []}


def before():
    return {
        "seats.json": {"chairs": {"oc": {"vendor": "codex", "roles": ["OC"]}, "revw": {"vendor": "claude", "roles": ["REV"]}}},
        "seating.json": {"oc": {"session_id": "s-1", "generation": 4}, "revw": {"session_id": "s-2", "generation": 1}},
        "chair_titles.json": {"oc": "The owner's assistant", "revw": "Reviewer"},
        "huddle.json": {"STEWARD": {"members": ["revw", "oc"]}, "OTHER": {"members": ["revw"]}},
        "requests.json": {"requests": {"rq-oc-g4": {"chair": "oc", "state": "wrapped"}, "rq-revw-g1": {"chair": "revw"}},
                          "holds": {"oc": {"x": 1}}, "targets": {"oc": {"vendor": "claude"}},
                          "late": {"k": {"chair": "oc", "sent": True}}, "reviews": {}},
        "hidden_seats.json": {"oc": True, "zed": True},
        "lifecycle.json": {"sess-1": ["seam"], "_handoffs": {"oc": {"at": 1}}},
        "layouts/home.json": LAYOUT,
    }


def after():
    got = before()
    got["seats.json"]["chairs"] = {"stew": got["seats.json"]["chairs"]["oc"], "revw": got["seats.json"]["chairs"]["revw"]}
    got["seating.json"] = {"stew": got["seating.json"]["oc"], "revw": got["seating.json"]["revw"]}
    got["chair_titles.json"] = {"stew": "The owner's assistant", "revw": "Reviewer"}
    got["huddle.json"]["STEWARD"]["members"] = ["revw", "stew"]
    req = got["requests.json"]
    req["requests"]["rq-oc-g4"]["chair"] = "stew"            # the id string stays: it is history
    req["holds"], req["targets"] = {"stew": {"x": 1}}, {"stew": {"vendor": "claude"}}
    req["late"]["k"]["chair"] = "stew"
    got["hidden_seats.json"] = {"stew": True, "zed": True}
    got["lifecycle.json"]["_handoffs"] = {"stew": {"at": 1}}
    got["layouts/home.json"] = {**LAYOUT, "windows": [{"name": "room", "chairs": ["revw", "stew"]}]}
    return got


class Files:
    """A temp folder of the room's state files, written, read back and marked."""
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.seats = self.dir / "seats.json"

    def put(self, files):
        for name, data in files.items():
            path = self.dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def read(self):
        return {str(p.relative_to(self.dir)).replace("\\", "/"): json.loads(p.read_text(encoding="utf-8"))
                for p in sorted(self.dir.rglob("*.json")) if p.name != chair_rename.MARKER}

    def marker(self):
        return self.dir / chair_rename.MARKER


class Migration(Files, unittest.TestCase):
    def test_every_store_moves_and_the_marker_goes_last(self):
        self.put(before())
        note = chair_rename.run(self.seats)
        self.assertIn("renamed to 'stew'", note)
        self.assertEqual(self.read(), after())
        self.assertFalse(self.marker().exists())

    def test_a_second_run_is_nothing(self):
        self.put(before())
        chair_rename.run(self.seats)
        self.assertIsNone(chair_rename.run(self.seats))
        self.assertEqual(self.read(), after())

    def test_a_crash_after_any_step_reruns_to_the_same_end(self):
        steps = 8                                              # seats, seating, titles, huddle, requests, hidden, lifecycle, one layout
        for crash in range(1, steps + 1):
            with self.subTest(crash_at_step=crash):
                self.setUp()
                self.put(before())
                real, calls = chair_rename._step, []

                def dying(path, edit, real=real, calls=calls, crash=crash):
                    calls.append(path)
                    if len(calls) == crash:
                        raise RuntimeError("power cut")
                    return real(path, edit)
                with mock.patch.object(chair_rename, "_step", dying), self.assertRaises(RuntimeError):
                    chair_rename.run(self.seats)
                self.assertTrue(self.marker().exists(), "the marker outlives a crash")
                chair_rename.run(self.seats)
                self.assertEqual(self.read(), after())
                self.assertFalse(self.marker().exists())

    def test_a_crash_between_the_registry_and_the_marker_removal_finishes_on_the_marker(self):
        self.put(before())
        with mock.patch.object(chair_rename.os, "remove", side_effect=OSError("locked")), self.assertRaises(OSError):
            chair_rename.run(self.seats)
        self.assertEqual(self.read(), after())
        self.assertTrue(self.marker().exists())
        self.assertIn("already moved", chair_rename.run(self.seats))
        self.assertFalse(self.marker().exists())

    def test_a_fresh_room_or_a_renamed_one_is_untouched(self):
        self.assertIsNone(chair_rename.run(self.seats))                       # no files at all
        self.put({"seats.json": {"chairs": {"stew": {"vendor": "codex", "roles": ["OC"]}}}})
        self.assertIsNone(chair_rename.run(self.seats))
        self.assertFalse(self.marker().exists())

    def test_refused_by_name_before_anything_moves(self):
        cases = {
            "a marker for another pair": {"chair_rename.json": {"from": "oc", "to": "x", "room": "steward"}},
            "a marker that will not read": {"chair_rename.json": "{not json"},
            "oc and stew in the registry": {"seats.json": {"chairs": {"oc": {}, "stew": {}}}},
            "oc and stew in seating": {"seating.json": {"oc": {}, "stew": {}}},
            "a store that will not read": {"huddle.json": "[1"},
            "oc and stew in a huddle": {"huddle.json": {"A": {"members": ["oc", "stew"]}}},
        }
        for name, bad in cases.items():
            with self.subTest(name):
                self.setUp()
                self.put({**before(), **bad})
                snapshot = {p: p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}
                with self.assertRaises(chair_rename.RenameError):
                    chair_rename.run(self.seats)
                self.assertEqual({p: p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}, snapshot,
                                 "no file moved and no marker was written")

    def test_another_rooms_chair_with_the_same_name_in_a_layout_or_huddle_is_not_the_point(self):
        self.put({**before(), "huddle.json": {"A": {"members": ["revw"]}}})
        chair_rename.run(self.seats)
        self.assertEqual(self.read()["huddle.json"], {"A": {"members": ["revw"]}})


def as_orch(files):
    """`after()` for another room's move (G113): the same files with `stew` read as `orch`."""
    return json.loads(json.dumps(files).replace('"stew"', '"orch"'))


class OrchMove(Files, unittest.TestCase):
    """P45-18: `oc` -> `orch` in any room but tsar and the Steward, ONLY on a request's marker, by the same steps."""
    ROOM = "dune"
    ASKED = {"from": "oc", "to": "orch", "room": "dune"}

    def run_in(self, room=ROOM):
        return chair_rename.run(self.seats, room)

    def test_a_requested_move_moves_every_store_and_the_marker_goes_last(self):
        self.put({**before(), "chair_rename.json": self.ASKED})
        note = self.run_in()
        self.assertIn("renamed to 'orch'", note)
        self.assertEqual(self.read(), as_orch(after()))
        self.assertFalse(self.marker().exists())
        self.assertIsNone(self.run_in())

    def test_a_room_that_holds_oc_is_never_moved_without_a_request(self):
        self.put(before())
        snapshot = {p: p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}
        self.assertIsNone(self.run_in())
        self.assertEqual({p: p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}, snapshot)
        self.assertEqual(self.read(), before())

    def test_a_crash_midway_reruns_to_the_same_end(self):
        self.put({**before(), "chair_rename.json": self.ASKED})
        real, calls = chair_rename._step, []

        def dying(path, edit):
            calls.append(path)
            if len(calls) == 3:
                raise RuntimeError("power cut")
            return real(path, edit)
        with mock.patch.object(chair_rename, "_step", dying), self.assertRaises(RuntimeError):
            self.run_in()
        self.assertTrue(self.marker().exists())
        self.run_in()
        self.assertEqual(self.read(), as_orch(after()))
        self.assertFalse(self.marker().exists())

    def test_a_marker_for_another_room_or_pair_and_a_registry_with_both_names_are_refused_by_name(self):
        cases = {
            "another room's marker": ({"chair_rename.json": {**self.ASKED, "room": "other"}}, self.ROOM),
            "the Steward's marker in this room": ({"chair_rename.json": {"from": "oc", "to": "stew", "room": "steward"}}, self.ROOM),
            "this room's marker in the Steward's": ({"chair_rename.json": self.ASKED}, "steward"),
            "oc and orch in the registry": ({"chair_rename.json": self.ASKED, "seats.json": {"chairs": {"oc": {}, "orch": {}}}}, self.ROOM),
        }
        for name, (bad, room) in cases.items():
            with self.subTest(name):
                self.setUp()
                self.put({**before(), **bad})
                snapshot = {p: p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}
                with self.assertRaises(chair_rename.RenameError):
                    self.run_in(room)
                self.assertEqual({p: p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}, snapshot, "nothing moved")


class Tokens(unittest.TestCase):
    """orch 752226: nobody copies the old `oc` token. mcp.Chairs.mint makes `stew.gN` fresh the first time it is asked, and the
    old token verifies for no `stew` generation. A FIXTURE token store, never the live file."""
    def test_stew_gets_a_fresh_token_and_ocs_buys_nothing(self):
        from room import mcp
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "fixture_tokens.json"
            path.write_text(json.dumps({"oc.g4": "OLD-OC-TOKEN"}), encoding="utf-8")
            chairs = mcp.Chairs(path)
            self.assertEqual(chairs.generations("stew"), set())
            fresh = chairs.mint("stew", 5)
            self.assertNotEqual(fresh, "OLD-OC-TOKEN")
            self.assertEqual(chairs.verify("stew", fresh), 5)
            self.assertIsNone(chairs.verify("stew", "OLD-OC-TOKEN"))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["oc.g4"], "OLD-OC-TOKEN", "the old key is left alone")


if __name__ == "__main__":
    unittest.main()
