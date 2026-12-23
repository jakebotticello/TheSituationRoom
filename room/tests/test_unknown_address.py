"""oc#208: a say or ask to an address that reaches nobody is refused by name. A bare role name ("VAL") matches the chair
grammar and used to be relayed to a file nobody reads; it is refused with the @ROLE hint, whether or not the declarations
file reads. An undeclared relay instance is refused when declarations are known.

    python -m unittest room.tests.test_unknown_address
"""
import pathlib
import tempfile
import unittest

from room import hidden_seats, mcp
from room.tests.test_bridge import ARC, Base


class UnknownAddress(Base):
    def refused(self, tool, to):
        args = {"to": to, "body": "x"} if tool == "say" else {"to": to, "items": ["D1: x"]}
        r = self.call(tool, args)
        self.assertTrue(r["isError"], r)
        return r["content"][0]["text"]

    def test_a_bare_role_is_refused_with_the_hint_even_with_no_declarations(self):
        for tool in ("say", "ask"):
            for role in ("VAL", "OC", "QC"):
                with self.subTest(tool=tool, role=role):
                    self.assertIn(f"use @{role}", self.refused(tool, role))
        self.assertEqual(self.log.since(0), [])

    def test_the_at_form_is_not_the_bare_role_refusal(self):
        """@VAL goes the role-resolution path (here nobody holds it, so it says so), never the bare-role hint."""
        self.assertNotIn("use @", self.refused("say", "@VAL"))

    def test_a_bare_role_inside_a_list_is_refused(self):
        self.assertIn("use @VAL", self.refused("say", ["room", "VAL"]))

    def test_an_undeclared_instance_is_refused_when_declarations_are_known(self):
        self.room.declared = lambda arc: {"oc": {}}
        self.assertIn("banana is not a chair", self.refused("say", "banana"))
        self.assertEqual(self.log.since(0), [])

    def test_declared_and_room_addresses_still_pass(self):
        self.chairs.mint("c2")
        self.room.declared = lambda arc: {"oc": {}, "zz": {}}
        out = self.call("say", {"to": ["oc", "zz", "jake", "room", "c2"], "body": "x", "alert": True})
        self.assertFalse(out["isError"])
        self.assertEqual(len(out["structuredContent"]["relayed"]), 3)      # oc, zz and jake cross; room and c2 stay in

    def test_an_empty_declarations_read_fails_open_for_instances_but_not_roles(self):
        self.room.declared = lambda arc: {}
        self.assertFalse(self.call("say", {"to": "banana", "body": "x"})["isError"])
        self.assertIn("use @VAL", self.refused("say", "VAL"))

    def test_a_removed_relay_participant_is_refused_by_name_before_anything_is_written(self):
        """oc#222: say and ask to a tombstoned instance are refused, bridge or no bridge, with nothing in the log."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        saved = hidden_seats.PATH
        hidden_seats.PATH = pathlib.Path(tmp.name) / "hidden_seats.json"
        self.addCleanup(setattr, hidden_seats, "PATH", saved)
        self.room.declared = lambda arc: {"oc": {}, "probe_cx": {}}
        self.assertFalse(self.call("say", {"to": "probe_cx", "body": "x"})["isError"], "positive control: not yet removed")
        before = len(self.log.since(0))
        hidden_seats.set_hidden("probe_cx", True)
        for tool in ("say", "ask"):
            for to in ("probe_cx", ["room", "probe_cx"]):
                with self.subTest(tool=tool, to=to):
                    self.assertIn("probe_cx was removed from the room roster", self.refused(tool, to))
        self.assertEqual(len(self.log.since(0)), before)
        hidden_seats.set_hidden("probe_cx", False)
        self.assertFalse(self.call("say", {"to": "probe_cx", "body": "x"})["isError"], "restored: it passes again")


if __name__ == "__main__":
    unittest.main()
