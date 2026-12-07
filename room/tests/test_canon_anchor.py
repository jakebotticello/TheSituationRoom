"""orch#53 S2b2: `anchor` and `anchor_set` as product code. Parity against the legacy librarian's own source exec'd on the S1 fixture tree (the
Oracle base in test_canon_boot pins the oracle's stores to a temp dir), the named divergences asserted, and the D4 recovery: a
missing later part of an anchor resets the session's served-document record, so the retry re-sends everything."""
import asyncio
import json
import pathlib
import unittest
from unittest import mock

from room import canon_anchor_tools, canon_mcp, canon_session_tools, canon_sessions
from room.tests import test_canon_boot as boot_tests

OLD_SID = boot_tests.OLD_SID
FLOOR = {"floor": ["universal/OWNER-RULES.md", "proj/BOOT.md"], "resend_every_n_anchors": 2}


@unittest.skipUnless(boot_tests.fixture.ORACLE.is_file(), "the legacy librarian's canon_librarian.py is not on this machine")
class Anchor(boot_tests.Oracle):
    def setUp(self):
        super().setUp()
        self.write(self.floor, json.dumps(FLOOR))
        self.old.boot("proj")
        canon_session_tools.boot("proj")

    def oracle(self, tool, **args):
        return getattr(self.old, tool)(sid=OLD_SID, **args)

    def same(self, tool, **args):
        want, got = self.oracle(tool, **args), getattr(canon_anchor_tools, tool)(**args)
        self.assertEqual(got, want, f"{tool}({args}) differs from the legacy librarian")
        return got

    def record(self):
        return self.store.get(self.sid)

    def test_anchors_match_wallaby_through_withheld_resent_changed_and_parts(self):
        text = self.same("anchor")                                         # #1: BOOT.md never served, the rest withheld
        self.assertIn("first time this session", text)
        self.assertIn("CURRENT IN YOUR CONTEXT", text)
        self.assertIn("PART 1 OF", self.same("anchor"))                    # #2: the Nth anchor re-sends unchanged bodies
        for part in (2, 3):
            self.same("anchor", part=part)
        self.same("anchor", part=99)
        (pathlib.Path(self.groups["proj"]["root"]) / "BOOT.md").write_text("project boot, edited\n", encoding="utf-8")
        self.assertIn("changed since your last read", self.same("anchor"))
        self.assertEqual(self.record()["seen"], self.old._SESSIONS[OLD_SID]["seen"])
        self.assertEqual(self.record()["anchors"], self.old._SESSIONS[OLD_SID]["anchors"])

    def test_anchor_sets_match_wallaby_and_replacing_one_is_announced_once(self):
        self.same("anchor_set", docs=["proj/canon/Alpha.md#1", "universal/OWNER-RULES.md#2.1"], turn=3)
        self.assertEqual(self.record()["set"], self.old._SESSIONS[OLD_SID]["set"])
        self.same("anchor")
        self.same("anchor_set", docs="proj/canon/Alpha.md\nproj/canon/Beta.md", turn=4)               # a string, and a replacement
        self.assertIn("SET CHANGED at turn 4", self.same("anchor"))
        self.assertNotIn("SET CHANGED", self.same("anchor"))
        self.assertEqual(self.record()["seen"], self.old._SESSIONS[OLD_SID]["seen"])

    def test_anchor_set_refusals_match_wallaby_and_register_nothing(self):
        self.same("anchor_set", docs="proj/canon/Alpha.md", turn=2)
        for args in ({"docs": ["proj/canon/Alpha.md", "nogroup/x.md"], "turn": 3}, {"docs": ["proj/canon/Beta.md#nope"], "turn": 3},
                     {"docs": ["proj/canon/tool.py#1"], "turn": 3}, {"docs": ["proj/credentials.md"], "turn": 3},
                     {"docs": "", "turn": 3}, {"docs": " \n ", "turn": 3}, {"docs": "proj/canon/Alpha.md"},
                     {"docs": 5, "turn": 3}, {"docs": ["malformed"], "turn": 3}):
            with self.subTest(args=args):
                self.same("anchor_set", **args)
                self.assertEqual(self.record()["set"], ["proj/canon/Alpha.md"])
        self.assertEqual(canon_anchor_tools.anchor_set(sid="a", session_id="b", docs="x", turn=1),
                         self.old.anchor_set(sid="a", session_id="b", docs="x", turn=1))
        self.assertEqual(canon_anchor_tools.anchor(sid="a", session_id="b"), self.old.anchor(sid="a", session_id="b"))

    def test_a_failed_save_fails_the_anchor_by_name_and_marks_nothing_served(self):
        before = self.record()
        with mock.patch.object(canon_sessions, "_write", side_effect=OSError("disk full")):
            result = canon_mcp._call("anchor", {})
        self.assertTrue(result["isError"] and "session store could not save" in result["content"][0]["text"])
        self.assertEqual(self.record(), before)
        self.assertIn("first time this session", canon_anchor_tools.anchor())            # the retry still has every body to send

    def test_a_missing_later_part_resets_the_served_record_and_the_retry_resends_everything(self):
        first = canon_anchor_tools.anchor()
        self.assertIn("PART 1 OF", first)
        canon_session_tools._parts.clear()                                                # eviction, or a restart between the parts
        text = canon_anchor_tools.anchor(part=2)
        self.assertTrue(text.startswith("ERROR: no part-1 delivery on record") and "re-sends every document in full" in text)
        self.assertEqual(self.record()["seen"], {})
        retry = canon_anchor_tools.anchor()
        self.assertIn("first time this session", retry)
        self.assertNotIn("CURRENT IN YOUR CONTEXT", retry)
        self.assertEqual(retry.count(" -> body below"), len(FLOOR["floor"]))              # every floor document, none withheld

    def test_a_new_short_part_one_retires_the_old_long_cache(self):
        """P37-6 R35: a long anchor cached, then a part 1 that fits one part; a delayed part 2 must not re-slice the old one."""
        self.assertIn("PART 1 OF", canon_anchor_tools.anchor())
        self.assertIn((self.sid, "anchor"), canon_session_tools._parts)
        with mock.patch.object(canon_anchor_tools, "_max_part_chars", lambda: 10 ** 9), \
                mock.patch.object(boot_tests.canon_serve, "_max_part_chars", lambda: 10 ** 9):       # _deliver splits with serve's
            self.assertNotIn("PART 1 OF", canon_anchor_tools.anchor())
        self.assertNotIn((self.sid, "anchor"), canon_session_tools._parts)
        self.assertTrue(canon_anchor_tools.anchor(part=2).startswith("ERROR: no part-1 delivery on record"))

    def test_a_failed_reset_fails_the_part_call_by_name_and_offers_no_retry(self):
        canon_anchor_tools.anchor()
        canon_session_tools._parts.clear()
        before = self.record()
        with mock.patch.object(canon_sessions, "_write", side_effect=OSError("disk full")):
            result = canon_mcp._call("anchor", {"part": 2})
        self.assertTrue(result["isError"] and "session store could not save" in result["content"][0]["text"])
        self.assertNotIn("re-sends every document", result["content"][0]["text"])
        self.assertEqual(self.record(), before)

    def test_the_tool_schemas_match_fastmcps_for_everything_but_the_description(self):
        theirs = {t.name: t.model_dump(mode="json", exclude_none=True) for t in asyncio.run(self.old.mcp.list_tools())}
        ours = {t["name"]: t for t in canon_mcp.tools_list()}
        for name in ("anchor", "anchor_set"):
            with self.subTest(tool=name):
                self.assertNotEqual(ours[name]["description"], theirs[name]["description"])
                self.assertEqual({k: v for k, v in ours[name].items() if k != "description"},
                                 {k: v for k, v in theirs[name].items() if k != "description"})
        self.assertEqual(sorted(ours), sorted(canon_mcp.TOOLS))


class Unverified(unittest.TestCase):
    def test_both_tools_are_refused_without_a_verified_session(self):
        self.assertTrue(canon_anchor_tools.anchor().startswith("ERROR: anchor needs a verified session"))
        self.assertTrue(canon_anchor_tools.anchor_set(docs="x/y.md", turn=1).startswith("ERROR: anchor_set needs a verified session"))


if __name__ == "__main__":
    unittest.main()
