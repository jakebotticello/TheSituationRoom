"""The librarian's rules (oc#17, oc room:31880, cxc2 room:31849): its reads are allowed (by default since oc#267), its identity
writes (declare, undeclare) are denied in rules.py BUILTIN where no rules.toml row can reopen them, and the
audit carries the caller's generation and session from the call itself.

    python -m unittest room.tests.test_wallaby_rule
"""
import pathlib
import tempfile
import unittest

from room import codex, config, rules
from room.tests.test_roles import Frozen
from room.tests.test_slice3 import FakeTime, LadderRig

W = "mcp__tsar__"
OLD = "mcp__wallaby-canon__"          # the name before the rename (orch#96)
READS = ("boot", "anchor", "fetch", "handoff", "universal", "spec", "canon", "tree", "allow", "now", "version", "pairs")
IDENTITY = ("declare", "undeclare")
CHAIRS = ("c1", "x1", "oc", "cc1", "cc2", "occ", "cxc", "cxw", None)
# An intentionally permissive rules.toml: the whole librarian, and then everything, allowed.
PERMISSIVE = '''profile = "present"
hold_s = 120

[[rule]]
class = "wide"
tool = ["mcp__tsar__*"]
disposition = "allow"
why = "wide"

[[rule]]
class = "wider"
tool = ["*"]
disposition = "allow"
why = "wider"
'''


class Rig(Frozen):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = str(pathlib.Path(self._tmp.name))

    def ev(self, r, chair, tool, ti=None):
        return r.evaluate(W + tool, ti or {}, self.ws, self.ws, chair=chair)


class Shipped(Rig):
    """The shipped rules.toml, not a copy."""

    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def test_each_librarian_read_is_allowed_by_default_for_every_chair(self):
        for chair in CHAIRS:
            for tool in READS:
                with self.subTest(chair=chair, tool=tool):
                    v = self.ev(self.r, chair, tool, {"group": "tsar", "name": "x.md"})
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_declare_and_undeclare_are_denied_for_every_chair(self):
        for chair in CHAIRS:
            for tool in IDENTITY:
                with self.subTest(chair=chair, tool=tool):
                    v = self.ev(self.r, chair, tool, {"sid": "s-any"})
                    self.assertEqual((v["disposition"], v["class"], v["rule"]), ("deny", "identity", "builtin"), v)

    def test_anchor_set_and_an_unknown_librarian_tool_are_allowed_by_default(self):
        """oc#267: only declare and undeclare are named (BUILTIN); anything else the librarian offers is default-allowed."""
        for tool in ("anchor_set", "x", "declare_v2"):
            with self.subTest(tool=tool):
                v = self.ev(self.r, "cc2", tool)
                self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)


    def test_the_old_wallaby_canon_name_is_denied_whole_for_every_chair(self):
        """orch#96, hard switch: a session still holding the old spelling fails loud, reads and identity writes alike."""
        for chair in CHAIRS:
            for tool in (*READS, *IDENTITY, "x"):
                with self.subTest(chair=chair, tool=tool):
                    v = self.r.evaluate(OLD + tool, {}, self.ws, self.ws, chair=chair)
                    self.assertEqual((v["disposition"], v["class"], v["rule"]), ("deny", "renamed", "builtin"), v)


class BuiltinBeatsAWideRow(Rig):
    def setUp(self):
        super().setUp()
        path = pathlib.Path(self.ws) / "rules.toml"
        path.write_text(PERMISSIVE, encoding="utf-8")
        self.r = rules.Rules(path)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def test_the_wide_row_is_live(self):
        """The positive control: this file really does allow the librarian, so the deny below is the builtin's."""
        self.assertEqual(self.ev(self.r, "cc2", "fetch")["disposition"], "allow")
        self.assertEqual(self.ev(self.r, "cc2", "anchor_set")["disposition"], "allow")

    def test_declare_and_undeclare_stay_denied(self):
        for chair in CHAIRS:
            for tool in IDENTITY:
                with self.subTest(chair=chair, tool=tool):
                    v = self.ev(self.r, chair, tool, {"sid": "s-any"})
                    self.assertEqual((v["disposition"], v["rule"]), ("deny", "builtin"), v)

    def test_the_old_name_stays_denied_under_the_wide_row(self):
        v = self.r.evaluate(OLD + "fetch", {}, self.ws, self.ws, chair="cc2")
        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("deny", "renamed", "builtin"), v)


class Audit(LadderRig):
    """The approval event names the caller's generation and session, from the call (oc room:31880 (2))."""

    def approval(self):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "approval"][-1]["meta"]

    def test_the_generation_and_session_given_at_judge_time_are_recorded(self):
        out = self.approvals(FakeTime()).decide("c1", {"tool_name": W + "declare", "tool_input": {"sid": "s-any"},
                                                        "tool_use_id": "d1", "session_id": "s-7"}, generation=7)
        self.assertEqual((out["decision"], out["class"]), ("deny", "identity"))
        m = self.approval()
        self.assertEqual((m["chair"], m["generation"], m["session_id"], m["tool"]), ("c1", 7, "s-7", W + "declare"))

    def test_none_given_is_an_explicit_unknown(self):
        self.approvals(FakeTime()).decide("c1", {"tool_name": W + "undeclare", "tool_input": {}, "tool_use_id": "d2"})
        m = self.approval()
        self.assertEqual((m["generation"], m["session_id"]), ("unknown", "unknown"))

    def test_a_codex_payload_records_its_thread_id_or_an_explicit_unknown(self):
        """__main__'s Codex judge builds its payload with codex.judge_payload: the thread id reaches the audit, and a
        connection with none yet records "unknown", never a substitute."""
        for session, recorded in (("thr-01a0dbd2", "thr-01a0dbd2"), (None, "unknown")):
            with self.subTest(session=session):
                self.approvals(FakeTime()).decide("c1", codex.judge_payload(W + "undeclare", {}, None, "d3", session),
                                                  generation=7)
                self.assertEqual(self.approval()["session_id"], recorded)


if __name__ == "__main__":
    unittest.main()
