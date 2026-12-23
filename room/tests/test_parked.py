"""P55-9 S1: the park marker's reader. Absent is not an error; anything present that cannot be used says why, by name."""
import json
import pathlib
import tempfile
import unittest

from room import parked

GOOD = {"v": 1, "room": "beta", "parked_at": 900.5, "by": "jake", "receipt": "r" * 32, "proof": "task Disabled; port 9002 refuses",
        "mode": "dormant", "seated": [{"chair": "oc", "roles": ["OC"], "generation": 3}, {"chair": "eng1", "roles": [], "generation": 1}]}


class Marker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name)
        self.entry = {"id": "beta", "port": 9002, "room_home": str(self.home)}

    def write(self, doc):
        (self.home / "parked.json").write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")

    def test_a_marker_that_is_exactly_the_schema_reads_back_whole(self):
        self.write(GOOD)
        self.assertEqual(parked.read(self.entry), (GOOD, None))

    def test_no_file_and_no_room_home_are_simply_absent(self):
        self.assertEqual(parked.read(self.entry), (None, None))
        self.assertEqual(parked.read({"id": "steward", "port": 8781}), (None, None))
        self.assertEqual(parked.read({"id": "beta", "room_home": ""}), (None, None))

    def test_an_unknown_key_is_refused_by_name(self):
        self.write({**GOOD, "grace": 5})
        marker, why = parked.read(self.entry)
        self.assertIsNone(marker)
        self.assertIn("does not handle ['grace']", why)

    def test_a_missing_key_is_named(self):
        self.write({k: v for k, v in GOOD.items() if k not in ("proof", "seated")})
        self.assertIn("lacks ['proof', 'seated']", parked.read(self.entry)[1])

    def test_another_rooms_marker_is_not_this_rooms(self):
        self.write({**GOOD, "room": "gamma"})
        self.assertIn("names room 'gamma', expected 'beta'", parked.read(self.entry)[1])

    def test_wrong_types_are_each_refused(self):
        bad = ({"v": 2}, {"v": True}, {"parked_at": "now"}, {"parked_at": 0}, {"parked_at": True}, {"parked_at": float("inf")},
               {"by": ""}, {"receipt": None}, {"proof": 4}, {"mode": " "}, {"seated": {}},
               {"seated": [{"chair": "oc", "roles": ["OC"]}]}, {"seated": [{"chair": "oc", "roles": ["OC"], "generation": True}]},
               {"seated": [{"chair": "oc", "roles": "OC", "generation": 1}]}, {"seated": [{"chair": "oc", "roles": [""], "generation": 1}]},
               {"seated": [{"chair": "oc", "roles": [], "generation": 1, "pane": 1}]}, {"seated": ["oc"]})
        for over in bad:
            self.write({**GOOD, **over})
            marker, why = parked.read(self.entry)
            self.assertIsNone(marker, over)
            self.assertTrue(why and why.startswith("parked.json"), (over, why))

    def test_a_file_that_is_not_json_or_not_an_object_reads_as_unusable_not_absent(self):
        for text in ("{", "[]", "null", ""):
            self.write(text)
            marker, why = parked.read(self.entry)
            self.assertIsNone(marker, text)
            self.assertIn("will not read", why, text)

    def test_a_directory_where_the_file_belongs_is_unusable(self):
        (self.home / "parked.json").mkdir()
        self.assertIn("will not read", parked.read(self.entry)[1])

    def test_a_marker_that_changes_on_disk_is_read_fresh(self):
        self.write(GOOD)
        self.assertIsNotNone(parked.read(self.entry)[0])
        self.write({**GOOD, "by": "x" * 5, "receipt": "q" * 40})      # a different size: the store's mtime-and-size key misses
        self.assertEqual(parked.read(self.entry)[0]["by"], "xxxxx")
        (self.home / "parked.json").unlink()
        self.assertEqual(parked.read(self.entry), (None, None))


KW = {"by": "jake", "receipt": "r" * 32, "proof": "task Disabled; port 9002 refuses", "mode": "dormant",
      "seated": [{"chair": "oc", "roles": ["OC"], "generation": 3}]}


class Writer(unittest.TestCase):
    """P55-9 S2: the writer, the clear, the Steward exclusion (QCA F6) and the guard's text."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name)
        self.entry = {"id": "beta", "port": 9002, "room_home": str(self.home)}

    def write(self, doc):
        (self.home / "parked.json").write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")

    def test_write_stores_exactly_the_schema_and_returns_what_it_read_back(self):
        got = parked.write(self.entry, now=lambda: 900.5, **KW)
        self.assertEqual(got, {"v": 1, "room": "beta", "parked_at": 900.5, **KW})
        self.assertEqual(json.loads((self.home / "parked.json").read_text(encoding="utf-8")), got)
        self.assertEqual(parked.read(self.entry), (got, None))

    def test_write_refuses_an_unknown_or_missing_key_by_name_and_writes_nothing(self):
        for kw, text in (({**KW, "grace": 5}, "unexpected keyword"), ({k: v for k, v in KW.items() if k != "proof"}, "proof")):
            with self.assertRaises(TypeError, msg=kw) as caught:         # the signature is the key list: an unhandled key is refused by name
                parked.write(self.entry, **kw)
            self.assertIn(text, str(caught.exception))
        for over in ({"by": ""}, {"seated": [{"chair": "oc", "roles": ["OC"], "generation": None}]}, {"mode": None}):
            with self.assertRaises(ValueError, msg=over):
                parked.write(self.entry, **{**KW, **over})
        self.assertFalse((self.home / "parked.json").exists())

    def test_write_refuses_the_steward_and_a_room_with_no_home(self):
        for entry in ({"id": "steward", "port": 8781, "room_home": str(self.home)}, {"id": "beta", "port": 9002}):
            with self.assertRaises(ValueError, msg=entry):
                parked.write(entry, **KW)
        self.assertFalse((self.home / "parked.json").exists())

    def test_a_write_that_reads_back_differently_is_an_error_not_a_marker(self):
        real = parked.read
        parked.read = lambda entry: ({"v": 1}, None)
        try:
            with self.assertRaises(OSError):
                parked.write(self.entry, **KW)
        finally:
            parked.read = real

    def test_the_steward_never_reads_as_parked_even_with_a_valid_looking_file_beside_its_home(self):
        self.write({**GOOD, "room": "steward"})
        for entry in ({"id": "steward", "port": 8781, "room_home": str(self.home)},      # service.ID
                      {"id": "other", "port": 8781, "room_home": str(self.home)}):       # service.PORT
            self.assertEqual(parked.read(entry), (None, None), entry)

    def test_clear_removes_it_and_confirms_and_a_second_clear_says_it_was_not_there(self):
        self.write(GOOD)
        self.assertIs(parked.clear(self.entry), True)
        self.assertFalse((self.home / "parked.json").exists())
        self.assertIs(parked.clear(self.entry), False)

    def test_clear_raises_when_the_marker_will_not_go(self):
        (self.home / "parked.json").mkdir()
        with self.assertRaises(OSError):
            parked.clear(self.entry)

    def test_the_guards_text_names_wake_and_never_fires_for_an_up_room_or_no_marker(self):
        self.assertIsNone(parked.refusal(self.entry, False, "restart it"))
        self.write(GOOD)
        self.assertIn("is parked; Wake it first, then restart it", parked.refusal(self.entry, False, "restart it"))
        self.assertIsNone(parked.refusal(self.entry, True, "restart it"))           # live identity wins over a stale marker
        self.write("{")
        self.assertIn("park marker will not read", parked.refusal(self.entry, False, "restart it"))
        self.assertIsNone(parked.refusal(self.entry, True, "restart it"))


def export(**over):
    block = {"v": 1, "checked": list(parked.GATE_ITEMS), "busy": [], "unknown": []}
    return {"mode": "dormant", "park": {**block, **over.pop("park", {})}, "seating": [], **over}


class Gate(unittest.TestCase):
    def test_a_dormant_room_with_a_clean_complete_block_may_park(self):
        self.assertIsNone(parked.gate_refusal(export()))

    def test_each_busy_item_and_each_unreadable_item_refuses_by_name(self):
        text = parked.gate_refusal(export(park={"busy": ["seats: oc is busy"], "unknown": ["seams: ValueError: bad"]}))
        self.assertIn("seats: oc is busy (busy)", text)
        self.assertIn("seams: ValueError: bad (cannot be checked)", text)
        self.assertTrue(text.startswith("Not parked: "))

    def test_a_mode_that_is_not_dormant_refuses_even_when_everything_else_is_clear(self):
        for mode in ("live", "away", None, "Dormant"):
            self.assertIn("Park needs Dormant", parked.gate_refusal(export(mode=mode)), mode)

    def test_a_missing_old_daemon_or_unbuilt_or_malformed_block_refuses(self):
        for data in ({"mode": "dormant"}, {"mode": "dormant", "park": {"unknown": "park could not be built (ValueError)"}},
                     {"mode": "dormant", "park": None}, {"mode": "dormant", "park": {"v": 2, "checked": [], "busy": [], "unknown": []}}):
            self.assertIn("no park block", parked.gate_refusal(data), data)

    def test_a_block_that_checked_less_or_other_than_the_gate_names_refuses(self):
        self.assertIn("checked", parked.gate_refusal(export(park={"checked": list(parked.GATE_ITEMS[:-1])})))
        self.assertIn("checked", parked.gate_refusal(export(park={"checked": list(reversed(parked.GATE_ITEMS))})))

    def test_a_malformed_busy_or_unknown_list_refuses(self):
        for key in ("busy", "unknown"):
            for bad in (None, "x", [1], {}):
                self.assertIn(f"{key} list is malformed", parked.gate_refusal(export(park={key: bad})), (key, bad))

    def test_a_payload_that_is_not_an_object_refuses(self):
        self.assertIn("not an object", parked.gate_refusal([]))

    def test_the_seated_list_comes_from_the_occupied_rows_only(self):
        data = {"seating": [{"chair": "oc", "state": "idle", "generation": 3, "roles": ["OC"]},
                            {"chair": "eng1", "state": "vacant", "generation": 1, "roles": []},
                            {"chair": "val", "state": "busy", "generation": 2}]}
        self.assertEqual(parked.seated_rows(data), [{"chair": "oc", "roles": ["OC"], "generation": 3},
                                                    {"chair": "val", "roles": [], "generation": 2}])

    def test_a_seat_whose_roles_are_not_a_list_of_names_is_an_error_never_a_guess(self):
        for roles in ("OC", 3, [1], [""], ""):
            with self.assertRaises(ValueError, msg=repr(roles)):
                parked.seated_rows({"seating": [{"chair": "oc", "state": "idle", "generation": 3, "roles": roles}]})

    def test_a_missing_or_malformed_seat_list_is_an_error_never_an_empty_marker(self):
        for data in ({}, {"seating": "x"}, {"seating": [{"chair": "oc"}]}, {"seating": ["oc"]}, []):
            with self.assertRaises(ValueError, msg=data):
                parked.seated_rows(data)


if __name__ == "__main__":
    unittest.main()
