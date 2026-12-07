"""S2a authority verdicts: aliases, conjunctive refusals and authoritative ask arcs."""
import ast
import dataclasses
import inspect
import types
import unittest
from unittest import mock

from room import codex, config, db, mcp, occupancy, roles, roomconfig, rules, steward
from room.approve import CAP_WHY, NO_DECIDER, NO_DECIDER_DENY, OC_CAP_WHY, OC_SELF, VAL_ABSENT, VAL_CAP_WHY
from room.desk import APPROVAL
from room.tests.test_occap import Rig
from room.tests.test_val import Occupancy as LiveOccupancy


class Authority(Rig):
    def verdict(self, held, tool, ti):
        r = rules.Rules(config.RULES, roles_of=lambda _: held, permissions_of=lambda _: ())
        return r.evaluate(tool, ti, str(self.ws), str(self.ws), chair="cc2")

    def test_open_read_and_config_behaviors_are_consulted_in_consumer_predicates(self):
        # Inspect control flow, without constructing paths or substituting judgments.
        self.assertEqual(roles.with_behavior("reads_secrets_openly"), ("OC",))
        self.assertEqual(roles.with_behavior("no_direct_config_edit"), ("OC",))
        for held, want in ((("OC",), True), (("orch", "Desk"), True), (("ENG",), False),
                           (("DESK",), False), (("QCA",), False), (("VAL",), False)):
            for flag in ("reads_secrets_openly", "no_direct_config_edit"):
                with self.subTest(held=held, flag=flag):
                    self.assertEqual(roles.has_behavior(held, flag), want)
        tree = ast.parse(inspect.getsource(rules.builtin))
        reads = [n for n in ast.walk(tree) if isinstance(n, ast.IfExp)
                 and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                         and c.func.attr == "has_behavior" and len(c.args) == 2
                         and isinstance(c.args[1], ast.Constant) and c.args[1].value == "reads_secrets_openly"
                         for c in ast.walk(n.test))]
        self.assertEqual(len(reads), 1)
        self.assertIsInstance(reads[0].test, ast.BoolOp)
        self.assertIsInstance(reads[0].test.op, ast.And)
        self.assertTrue(any(isinstance(n, ast.Name) and n.id == "OC_OPEN_TOOLS" for n in ast.walk(reads[0].test)))
        self.assertEqual(reads[0].body.value, None)
        self.assertIsInstance(reads[0].orelse, ast.Call)
        tree = ast.parse(inspect.getsource(rules._config_hit))
        configs = [n for n in ast.walk(tree) if isinstance(n, ast.If)
                   and isinstance(n.test, ast.Call) and isinstance(n.test.func, ast.Attribute)
                   and n.test.func.attr == "has_behavior" and len(n.test.args) == 2
                   and isinstance(n.test.args[1], ast.Constant) and n.test.args[1].value == "no_direct_config_edit"]
        self.assertEqual(len(configs), 3)
        for node in configs:
            self.assertEqual(node.test.args[0].id, "held")
        # Each branch named by its final deny's reason expression; a deliberate reason-text change updates this pin too (orch#101).
        self.assertEqual({ast.unparse(node.body[-1].value.args[2]) for node in configs},
                         {"OC_CONFIG_WHY + ' (git config)'", "OC_CONFIG_WHY + ' (a write through an expansion)'",
                          "_with_hint(_named(OC_CONFIG_WHY, entry), command, entry)"})

    def test_queue_and_config_verdicts_preserve_alias_and_multi_role_authority(self):
        # orch normalizes to canonical OC's existing live-config denial.
        for held, edit, queue in (
            (("OC",), "deny", "deny"), (("orch",), "deny", "deny"),
            (("ENG",), "escalate", "escalate"), (("engi", "Desk"), "escalate", "escalate"),
            (("QCA",), "escalate", "allow"), (("qc_a",), "escalate", "allow"),
            (("REV",), "escalate", "escalate"), (("VAL",), "escalate", "escalate"),
            (("DESK",), "escalate", "escalate"), (("OC", "QCA"), "deny", "allow"),
        ):
            with self.subTest(held=held):
                self.assertEqual(self.verdict(held, "Edit", {"file_path": str(self.ws / ".claude" / "settings.json"),
                                 "old_string": "a", "new_string": "b"})["disposition"], edit)
                self.assertEqual(self.verdict(held, rules.FABLE_TOOL,
                                 {"path": str(config.REPO / "room" / "config.py")})["disposition"], queue)

    def test_rule_targets_accept_escalation_validation_aliases_only(self):
        text = '[[rule]]\nclass = "sample"\ntool = ["Write"]\ndisposition = "escalate"\nwhy = "sample"\nto = "{}"\n'
        for target in ("@OC", "@orch", "@Orchestrator", "@VAL", "@vali", "@Validator", "oc", "jake"):
            with self.subTest(target=target):
                rules.parse(text.format(target))
        for target in ("@DESK", "@ENGI", "@qc_a", "@revw", "@missing", "ORCH"):
            with self.subTest(target=target), self.assertRaises(rules.RulesError):
                rules.parse(text.format(target))

    def test_escalation_and_validation_aliases_use_readiness_and_self_gates(self):
        cfg = roomconfig.current()
        chairs = dict(cfg.chairs, val=roomconfig.Chair("codex", roles=("VAL",), arc=self.room.arc))
        roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs))
        self.room.occupancy = live = LiveOccupancy()
        live.up = dict.fromkeys(chairs)
        a = self.approvals()
        for target in ("@OC", "@orch", "@Orchestrator"):
            self.assertEqual(a._target("cc2", {"to": target}), "@OC")
            self.assertIs(a._target("oc", {"to": target}), OC_SELF)
        for target in ("@VAL", "@vali", "@Validator"):
            self.assertEqual(a._target("cc2", {"to": target}), "@VAL")
            self.assertIs(a._target("val", {"to": target}), VAL_ABSENT)
        live.up["val"] = "booting"
        self.assertIs(a._target("cc2", {"to": "@vali"}), VAL_ABSENT)
        live.up["val"] = None
        self.at(roomconfig.default_limits()["VAL"]["hard"], "val")
        self.assertIs(a._target("cc2", {"to": "@vali"}), VAL_ABSENT)
        self.assertEqual(a.cap_why("val"), VAL_CAP_WHY)
        self.assertEqual(a.cap_why("oc"), OC_CAP_WHY)
        self.assertEqual(a.cap_why("cc2"), CAP_WHY)

    def test_the_steward_owner_asks_the_owner_where_any_other_owner_is_denied_its_own_call(self):
        """P37-28b (revw 892604): Stew is its room's only owner, so its escalation targets the owner; any other owner chair keeps OC_SELF."""
        cfg = roomconfig.current()
        chairs = {n: c for n, c in cfg.chairs.items() if "OC" not in c.roles}
        chairs["stew"] = roomconfig.Chair("codex", roles=("STEW",), arc=self.room.arc)
        roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs))
        self.room.occupancy = live = LiveOccupancy()
        live.up = dict.fromkeys(chairs)
        a = self.approvals()
        for verdict in ({"to": "@OC"}, {"class": "config surface"}):
            with mock.patch.object(steward, "is_steward_room", return_value=True):
                self.assertEqual(a._target("stew", verdict), "jake", verdict)
            with mock.patch.object(steward, "is_steward_room", return_value=False):
                chairs_oc = dict(chairs, stew=roomconfig.Chair("codex", roles=("OC",), arc=self.room.arc))
                roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs_oc))
                self.assertIs(a._target("stew", verdict), OC_SELF, verdict)
                roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs))

    def test_changed_behavior_owner_changes_decisions_without_role_literals(self):
        table = {key: dict(row) for key, row in roles.ROLE_TABLE.items()}
        for row in table.values():
            row["behaviors"] = tuple(f for f in row["behaviors"] if f != "never_hard_stopped")
        table["ENG"]["behaviors"] += ("never_hard_stopped",)
        with mock.patch.object(roles, "ROLE_TABLE", table):
            a = self.approvals()
            self.assertIsNone(a._enforced("cc2", "hard"))
            self.assertEqual(a._enforced("oc", "hard"), "hard")
            self.assertEqual(a._enforced("cc2", "unknown"), "unknown")
        # Target flags are validated as single-owner; routing must follow that owner.
        for row in table.values():
            row["behaviors"] = tuple(f for f in row["behaviors"] if f not in ("receives_escalations", "validates"))
        table["VAL"]["behaviors"] += ("receives_escalations",)
        table["OC"]["behaviors"] += ("validates",)
        roomconfig.freeze(dataclasses.replace(roomconfig.current(), chairs={
            **roomconfig.current().chairs,
            "val": roomconfig.Chair("codex", roles=("VAL",), arc=self.room.arc),
        }))
        self.room.occupancy = live = LiveOccupancy()
        live.up = dict.fromkeys(roomconfig.current().chairs)
        with mock.patch.object(roles, "ROLE_TABLE", table):
            a = self.approvals()
            self.assertEqual(a._target("cc2", {}), "@VAL")
            self.assertEqual(a._target("cc2", {"to": "@orch"}), "@OC")
            self.assertEqual(codex._recovery_event("cc2", codex.RECOVERED, {}, {}, {})[0]["to"], ["@VAL"])

    def test_predecessor_selector_aliases_preserve_candidate_and_literal_limits(self):
        prev = occupancy.Principal("cc2", 1, "prev")
        current = occupancy.Principal("cc2", 2)
        candidate = occupancy.Principal("cc2", 3, "candidate")
        occ = types.SimpleNamespace(candidate_ack_why=lambda *_: None)
        for target in ("cc2", "oc", "@OC", "@orch", "@Orchestrator"):
            self.assertTrue(occupancy.Occupancy.say_allowed(occ, prev, [target]))
        for target in ("orch", "@DESK", "@vali", "cc1", "room", "@missing"):
            self.assertFalse(occupancy.Occupancy.say_allowed(occ, prev, [target]))
        self.assertTrue(occupancy.Occupancy.say_allowed(occ, current, ["room"]))
        self.assertTrue(occupancy.Occupancy.say_allowed(occ, candidate, ["room"], "ack"))
        self.assertFalse(occupancy.Occupancy.say_allowed(occ, candidate, ["@orch"], "ack"))


class AskArc(Rig):
    def setUp(self):
        super().setUp()
        cfg = roomconfig.current()
        chairs = dict(cfg.chairs)
        for arc, desk in (("B_arc", True), ("C_arc", False)):
            prefix = arc[0].lower()
            chairs[prefix + "oc"] = roomconfig.Chair("codex", roles=("OC",), arc=arc)
            chairs[prefix + "eng"] = roomconfig.Chair("codex", roles=("ENG",), arc=arc)
            if desk:
                chairs[prefix + "desk"] = roomconfig.Chair("codex", roles=("ENG", "DESK"), arc=arc)
            (self.root / arc / "inbox").mkdir(parents=True)
        # Inject a future two-arc registry without changing the rollout table.
        roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs))
        self.store.set_roster([{"instance": c, "arc": cfg.arc_of(c) or row.arc, "status": "idle"} for c, row in chairs.items()])
        self.up.up |= set(chairs)                          # room chairs that are up: only they can rule (R1)
        for chair in chairs:                               # P49-40b: bridge off, recipient must be a room chair
            self.chairs.mint(chair)
        for chair in ("oc", "boc", "coc"):
            self.state[chair] = {"session": "dark-" + chair, "used": None, "booted_s": 600}

    def test_lease_readiness_config_self_and_capped_refusals_are_arc_scoped(self):
        a = self.approvals()
        self.assertEqual(a._target("cc2", {}), "@DESK")
        self.assertEqual(a._target("beng", {}), "@DESK")
        self.assertIs(a._target("ceng", {}), NO_DECIDER)
        for asker in ("cc1", "bdesk"):
            self.assertIs(a._target(asker, {}), NO_DECIDER)
        for asker in ("cc2", "beng"):
            self.assertIs(a._target(asker, {"class": "config surface"}), NO_DECIDER)
        self.at(roomconfig.default_limits()["DESK"]["hard"], "bdesk")
        self.assertIs(a._target("beng", {}), NO_DECIDER)
        self.assertEqual(a._target("cc2", {}), "@DESK")
        start = [e for e in self.events("desk_lease", state="start") if e["arc"] == "C_arc"][0]
        self.assertEqual(start["meta"]["desk"], [])
        out = a._escalate("ceng", "Write", {"file_path": self.outside}, {"why": "sample"})
        self.assertEqual(out[:2], ("L2", "deny"))
        self.assertEqual(out[2], NO_DECIDER_DENY)

    def test_old_ask_lease_answer_is_scoped_to_ask_arc_in_both_gates(self):
        a = self.approvals()
        for asker, owner, other in (("cc2", "cc1", "bdesk"), ("beng", "bdesk", "cc1")):
            for selector in ("@OC", "@orch", "@Orchestrator"):
                with self.subTest(asker=asker, selector=selector):
                    ask = self.room._ask(asker, {"to": selector, "items": ["D1: allow sample?"]}, ask_type=APPROVAL)["id"]
                    with self.assertRaises(mcp.ToolError):
                        self.room.call(other, "answer", {"ref": ask, "disposition": "approve"})
                    self.assertIsNone(a._answer(ask,selector, asker))
                    self.room.call(owner, "answer", {"ref": ask, "disposition": "approve"})
                    self.assertEqual(a._answer(ask,selector, asker)[::2], ("approve", owner))
                    forged = self.room._ask(asker, {"to": selector, "items": ["D1: separate sample?"]},
                                            ask_type=APPROVAL)["id"]
                    db.record(self.log, self.store, frm=other, to=[asker], kind="answer", arc=self.room._arc(asker),
                              refs=[forged], body="forged", meta={"disposition": "approve"})
                    self.assertIsNone(a._answer(forged,selector, asker))

    def test_config_grants_no_desk_and_lease_end_never_lend_authority(self):
        a = self.approvals()
        for asker, owner in (("cc2", "cc1"), ("beng", "bdesk"), ("ceng", "cc1")):
            ask = self.room._ask(asker, {"to": "@orch", "items": ["D1: allow config?"]},
                                 ask_type=APPROVAL, config_grant=True)["id"]
            with self.assertRaises(mcp.ToolError):
                self.room.call(owner, "answer", {"ref": ask, "disposition": "approve"})
            self.assertIsNone(a._answer(ask,"@orch", asker))
        ask = self.room._ask("cc1", {"to": "@orch", "items": ["D1: own ask?"]}, ask_type=APPROVAL)["id"]
        with self.assertRaises(mcp.ToolError):
            self.room.call("cc1", "answer", {"ref": ask, "disposition": "approve"})
        self.state["oc"] = {"session": "new", "used": 1, "booted_s": 1}
        ask = self.room._ask("cc2", {"to": "@orch", "items": ["D1: after lease?"]}, ask_type=APPROVAL)["id"]
        with self.assertRaises(mcp.ToolError):
            self.room.call("cc1", "answer", {"ref": ask, "disposition": "approve"})
        self.assertIsNone(a._answer(ask,"@orch", "cc2"))

    def test_cap_notices_name_only_the_capped_chairs_arc_desk(self):
        a = self.approvals()
        a._tell_capped("boc", "unknown")
        event = self.events("cap_unknown")[-1]
        self.assertEqual(event["to"], ["boc", "bdesk"])
        a._tell_capped("coc", "unknown")
        self.assertEqual(self.events("cap_unknown")[-1]["to"], ["coc"])
