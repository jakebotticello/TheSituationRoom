"""P57-2: the instruction manual's per-seat lists. The entry checker (red controls beside the passing cases), serving by role, room,
vendor and permission, the boot list file, and the `tsartools` tool, all from canon/manual/entries.jsonl.

    python -m unittest room.tests.test_manual
"""
import hashlib
import json
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from room import canon, config, manual, mcp, roomconfig
from room.tests.test_canon import Tree
from room.tests.test_mcp import Base
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule

SHIPPED = config.REPO / "canon" / "manual"
GOOD = {"id": "IM-0001", "task": "t", "trigger": "w", "applicability": ["product"], "vendor": ["ANY"], "actor": ["ANY"],
        "recipient": ["VAL"], "kind": "call",
        "call": {"tool": "mcp__room__ask", "args": {"to": "@VAL", "items": ["D1: allow <command>?"]},
                 "contract": {"ref": "room/mcp.py ask", "how": "schema", "checked": "2026-12-19"}},
        "guide": None, "source": ["SOP#3"], "home": {"kind": "sop", "ref": "SOP#3", "verified": True},
        "refuse": "no command before VAL grants it", "escalate": None, "status": "live", "checked": "2026-12-19"}
HELD = {"status": "unhomed", "home": {"kind": "none", "ref": "", "verified": False}, "flag": "waits for a home decision"}


def entry(**change):
    return {**json.loads(json.dumps(GOOD)), **change}


def lines(*entries):
    return "\n".join(json.dumps(e) for e in entries)


def contracts():
    return manual._contracts(json.loads((SHIPPED / "contracts.json").read_text(encoding="utf-8"))["tools"])


def ids(served):
    return [e["id"] for e in served]


class Checker(unittest.TestCase):
    def problems(self, e):
        return manual.check(e, set(), contracts())

    def test_a_good_entry_passes_and_each_malformed_one_is_refused(self):
        self.assertEqual(self.problems(GOOD), [])
        shell = {"tool": "Bash", "args": {"command": "x"}, "contract": {"ref": "x", "how": "schema", "checked": "2026-12-19"}}
        for name, bad in {
            "unknown key": entry(extra=1), "bad role": entry(actor=["CEO"]), "actor is the recipient": entry(actor=["VAL"]),
            "stale without flag": entry(status="stale"), "live with flag": entry(flag="x"), "live without refuse": entry(refuse=None),
            "live blank refuse": entry(refuse="  "), "live unverified home": entry(home={"kind": "sop", "ref": "x", "verified": False}),
            "live home none": entry(home={"kind": "none", "ref": "", "verified": False}), "bad date": entry(checked="12-19-26"),
            "rule with a call": entry(kind="rule"), "operational without guide": entry(kind="operational", call=None),
            "applicability a string": entry(applicability="tsar"), "product mixed": entry(applicability=["product", "tsar"]),
            "bad vendor": entry(vendor=["gemini"]), "bad needs": entry(needs=["admin"]), "bad view": entry(view=["wiki"]),
            "shell form claimed as schema": entry(call=shell), "canon-copied live form": entry(call={
                **GOOD["call"], "contract": {"ref": "x", "how": "canon", "checked": "2026-12-19"}}),
        }.items():
            with self.subTest(name):
                self.assertTrue(self.problems(bad), name)
        self.assertEqual(self.problems(entry(kind="operational", call=None, guide="P49-1 setup guide")), [])

    def test_a_room_tool_form_is_checked_against_the_live_schema(self):
        """Not a snapshot: a changed room tool schema refuses a form that no longer fits it."""
        for call in ({"to": "@VAL", "body": "x"}, {"to": "@VAL"}):          # `ask` takes items, not body, and requires it
            with self.subTest(call):
                self.assertTrue(self.problems(entry(call={**GOOD["call"], "args": call})))
        with mock.patch.dict(mcp.Room.TOOLS, {"ask": {**mcp.Room.TOOLS["ask"], "required": ["to", "items", "later"]}}):
            self.assertIn("required arg 'later' missing for mcp__room__ask", self.problems(GOOD))
        self.assertTrue(self.problems(entry(call={**GOOD["call"], "tool": "mcp__room__nope"})))


class Hardening(unittest.TestCase):
    """The f-r follow-up: a typo or a wrong shape in the manual's files is a named refusal, never a crash or a silent drop."""

    def refused(self, e):
        return manual.check(e, set(), contracts())

    def test_a_recipient_and_a_permission_are_checked_against_the_vocabulary_the_message_names(self):
        for recipient in (["Val"], ["@VAL"], ["VAL", ""], [["VAL"]]):
            with self.subTest(recipient=recipient):
                self.assertTrue(self.refused(entry(recipient=recipient)))
        for ok in (["VAL"], ["jake"], ["room"], None):
            self.assertEqual(self.refused(entry(recipient=ok)), [], ok)
        for need in ("permission:browsr", "permission:git  push", "role:CEO", "permission:"):
            with self.subTest(need=need):
                self.assertTrue(self.refused(entry(needs=[need])))
        self.assertEqual(self.refused(entry(needs=["permission:git push", "role:ENG", "permission:browser"])), [])

    def test_an_enum_argument_must_be_an_allowed_value_or_a_string_placeholder(self):
        allowed = mcp.Room.TOOLS["answer"]["properties"]["disposition"]["enum"]

        def answer(value):
            return entry(call={"tool": "mcp__room__answer", "args": {"ref": "room:1", "disposition": value},
                               "contract": {"ref": "answer schema", "how": "schema", "checked": "2026-12-19"}})
        for bad in (0, None, [allowed[0]], {"op": 1}, "bogus"):
            with self.subTest(value=bad):
                self.assertTrue(self.refused(answer(bad)))
        for ok in (allowed[0], "<disposition>"):
            self.assertEqual(self.refused(answer(ok)), [], ok)

    def test_no_snapshot_stands_in_for_a_room_tool_the_live_schema_lacks(self):
        stale = {"props": ["a"], "required": [], "enums": {}}
        merged = manual._contracts({"mcp__room__removed_tool": stale, "Bash": stale})
        self.assertNotIn("mcp__room__removed_tool", merged)
        self.assertIn("Bash", merged)
        gone = entry(call={"tool": "mcp__room__removed_tool", "args": {"a": 1},
                           "contract": {"ref": "x", "how": "run", "checked": "2026-12-19"}})
        self.assertIn("tool 'mcp__room__removed_tool' has no contract: the form cannot be checked",
                      manual.check(gone, set(), manual._contracts({"mcp__room__removed_tool": stale})))

    def test_a_value_of_the_wrong_shape_is_a_manual_error_naming_its_line(self):
        for name, bad in (("id a list", entry(id=["IM-0001"])), ("actor an element list", entry(actor=[["ENG"]])),
                          ("home kind a list", entry(home={"kind": [], "ref": "x", "verified": True})),
                          ("view an element object", entry(view=[{}]))):
            with self.subTest(name), self.assertRaisesRegex(manual.ManualError, r"line 2: "):
                manual.parse(lines(GOOD, bad), contracts())
        with self.assertRaisesRegex(manual.ManualError, r"line 1: malformed entry \(KeyError"):
            manual.parse(lines(GOOD), {"mcp__room__ask": {"props": []}})      # a contract spec without its required keys

    def test_a_bad_file_in_the_folder_is_a_manual_error_not_a_crash_and_the_boot_list_says_so(self):
        good = (SHIPPED / "entries.jsonl").read_bytes()
        cases = {"a cp1252 byte": ("entries.jsonl", good + "\n# \u2014".encode("cp1252", "replace") + b"\x97"),
                 "a list for contracts": ("contracts.json", b"[]"), "tools null": ("contracts.json", b'{"tools": null}'),
                 "tools a list": ("contracts.json", b'{"tools": []}'), "no tools key": ("contracts.json", b"{}"),
                 "a spec missing its keys": ("contracts.json", b'{"tools": {"Bash": {"props": []}}}')}
        for name, (target, data) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                folder = pathlib.Path(tmp)
                for f in ("entries.jsonl", "contracts.json"):
                    shutil.copy(SHIPPED / f, folder / f)
                (folder / target).write_bytes(data)
                with self.assertRaises(manual.ManualError):
                    manual.load(folder)
                self.assertTrue(manual.boot_text(["ENG"], "tsar", "claude", (), folder).startswith("manual unavailable: "))


class Serve(unittest.TestCase):
    def served(self, text, roles=("OC",), room="tsar", vendor="claude", permissions=(), **kw):
        return ids(manual.serve(manual.parse(text, contracts()), list(roles), room, vendor, permissions, **kw))

    def test_only_live_entries_serve_and_the_recipient_is_left_out(self):
        text = lines(GOOD, {**entry(id="IM-0002"), **HELD})
        self.assertEqual(self.served(text), ["IM-0001"])
        self.assertEqual(self.served(text, roles=("VAL",)), [])

    def test_room_vendor_and_roles_filter_the_list(self):
        tsar_only = lines(entry(applicability=["tsar"]))
        self.assertEqual((self.served(tsar_only), self.served(tsar_only, room="steward"), self.served(tsar_only, room="kestrel")),
                         (["IM-0001"], [], []))
        both = lines(entry(applicability=["tsar", "steward"]))
        self.assertEqual((self.served(both, room="steward"), self.served(both, room="kestrel")), (["IM-0001"], []))
        self.assertEqual(self.served(lines(entry()), room="kestrel", vendor="codex"), ["IM-0001"])
        codex = lines(entry(vendor=["codex"]))
        self.assertEqual((self.served(codex), self.served(codex, vendor="codex")), ([], ["IM-0001"]))
        only_eng = lines(entry(actor=["ENG"]))
        self.assertEqual((self.served(only_eng), self.served(only_eng, roles=("DESK", "ENG"))), ([], ["IM-0001"]))

    def test_every_need_must_be_met_by_a_held_role_and_a_granted_permission(self):
        text = lines(entry(needs=["role:DESK", "permission:git push"], actor=["DESK"]))
        self.assertEqual(self.served(text, roles=("DESK",)), [])
        self.assertEqual(self.served(text, roles=("DESK",), permissions=("browser",)), [])
        self.assertEqual(self.served(text, roles=("DESK",), permissions=("git_push",)), ["IM-0001"])
        self.assertEqual(self.served(lines(entry(needs=["none"]))), ["IM-0001"])

    def test_view_and_q_narrow_the_list_and_a_rule_defaults_to_the_sop_view(self):
        rule = entry(id="IM-0002", kind="rule", call=None, task="Keep the room quiet")
        text = lines(GOOD, rule)
        self.assertEqual((self.served(text, view="tools"), self.served(text, view="sop"), self.served(text, view="quickref")),
                         (["IM-0001"], ["IM-0002"], []))
        self.assertEqual(self.served(text, q="QUIET"), ["IM-0002"])
        self.assertEqual((self.served(text, q="im-0002"), self.served(text, q="IM-0001")), (["IM-0002"], ["IM-0001"]))     # by id

    def test_a_bad_file_refuses_whole_and_names_the_line(self):
        for name, text, why in (("an invalid entry", lines(GOOD, entry(id="IM-0003", extra=1)), "line 2"),
                                ("a duplicate id", lines(GOOD, GOOD), "duplicate id IM-0001"),
                                ("a non-JSON line", lines(GOOD) + "\n{nope", "not JSON")):
            with self.subTest(name), self.assertRaisesRegex(manual.ManualError, why):
                manual.parse(text, contracts())


class Shipped(unittest.TestCase):
    def test_the_shipped_entries_load_under_the_live_schemas_and_every_role_is_served_something(self):
        entries, sha = manual.load()
        self.assertEqual(sha, hashlib.sha256((SHIPPED / "entries.jsonl").read_bytes()).hexdigest())
        self.assertTrue(any(e["status"] == "live" for e in entries))
        for role in ("OC", "ENG", "DESK"):
            self.assertTrue(manual.serve(entries, [role], "tsar", "claude", ("browser", "git_push")), role)

    def test_a_changed_entry_changes_the_next_boot_list_and_a_broken_file_says_so_without_failing(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp)
            for name in ("entries.jsonl", "contracts.json"):
                shutil.copy(SHIPPED / name, folder / name)
            before = manual.boot_text(["ENG"], "tsar", "claude", (), folder)
            text = (folder / "entries.jsonl").read_text(encoding="utf-8")
            (folder / "entries.jsonl").write_text(text.replace("Ask VAL before any test run", "Ask VAL FIRST, always"), encoding="utf-8")
            after = manual.boot_text(["ENG"], "tsar", "claude", (), folder)
            self.assertIn("Ask VAL before any test run", before)
            self.assertIn("Ask VAL FIRST, always", after)
            self.assertNotEqual(before.splitlines()[0], after.splitlines()[0])         # the heading carries the file's new sha
            (folder / "entries.jsonl").write_text(text + "\n{nope", encoding="utf-8")
            self.assertTrue(manual.boot_text(["ENG"], "tsar", "claude", (), folder).startswith("manual unavailable: "))
            self.assertTrue(manual.boot_text(["ENG"], "tsar", "claude", (), folder / "absent").startswith("manual unavailable: "))


class BootFile(Tree):
    def test_the_list_is_a_read_file_after_the_sop_card_and_the_ack_counts_it(self):
        m = canon.manifest("proj", "c1", 3, sources=self.sources, folder=self.out, identity="ID\n", sop="SOP\n", tools="LIST\n")
        names = [pathlib.PurePath(p).name for p in m["reads"]]
        self.assertEqual(names[:3], ["c1_g3_identity.md", "c1_g3_sop.md", "c1_g3_tools.md"])
        self.assertEqual((self.out / "c1_g3_tools.md").read_text(encoding="utf-8"), "LIST\n")
        self.assertIn(f"booted proj {m['count']} ", (self.out / "c1_g3.md").read_text(encoding="utf-8"))
        self.assertNotIn("_tools.md", "".join(canon.manifest("proj", "c2", 3, sources=self.sources, folder=self.out)["reads"]))


class Tool(Base):
    def setUp(self):
        super().setUp()
        cfg = roomconfig.RoomConfig(chairs={"eng1": roomconfig.Chair("claude", roles=("ENG",), arc="T_arc"),
                                            "desk1": roomconfig.Chair("codex", roles=("DESK",), permissions=("git_push",), arc="T_arc"),
                                            "bare": roomconfig.Chair("claude", roles=(), arc="T_arc")})
        old = roomconfig.freeze(cfg)
        self.addCleanup(roomconfig.freeze, old)

    def test_a_seat_is_served_its_own_list_from_its_roles_vendor_and_permissions(self):
        eng = self.call("tsartools", {}, chair="eng1")["structuredContent"]["manual"]
        desk = self.call("tsartools", {"q": "push"}, chair="desk1")["structuredContent"]["manual"]
        self.assertTrue(eng.startswith("MANUAL for ENG in room %s on claude (view tools)" % config.PROJECT), eng[:80])
        self.assertIn("MANUAL for DESK in room %s on codex" % config.PROJECT, desk)
        self.assertIn("mcp__room__ask", eng)

    def test_a_bad_view_a_roleless_seat_and_a_missing_manual_are_refused_by_name(self):
        r = self.call("tsartools", {"view": "wiki"}, chair="eng1")
        self.assertTrue(r["isError"] and "view" in r["content"][0]["text"])
        r = self.call("tsartools", {}, chair="bare")
        self.assertTrue(r["isError"] and "no seat role" in r["content"][0]["text"])
        with mock.patch.object(manual, "source_dir", return_value=pathlib.Path("C:/absent-manual")):
            r = self.call("tsartools", {}, chair="eng1")
        self.assertTrue(r["isError"] and "manual" in r["content"][0]["text"])

    def test_the_tool_takes_no_role_or_room_argument(self):
        self.assertEqual(sorted(mcp.Room.TOOLS["tsartools"]["properties"]), ["q", "view"])
        self.assertTrue(self.call("tsartools", {"role": "OC"}, chair="eng1")["isError"])


if __name__ == "__main__":
    unittest.main()
