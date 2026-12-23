"""The `runner` MCP tool (room/mcp.py): OC-only, and a thin, faithful wrapper of room/runner.py."""
import dataclasses
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import db, desk, mcp, roomconfig, runner, writes
from room.store import Store

RESET, MOVE, ACL = runner.RESET_VERB, runner.MOVE_VERB, runner.ACL_VERB


class RunnerTool(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        (self.root / "inbox").mkdir()
        (self.root / "outbox").mkdir()
        self.log = db.Log(self.root / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(Store(), self.log, "T_arc")
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        roomconfig.freeze(dataclasses.replace(roomconfig.current(),
                          chairs={"oc1": roomconfig.Chair(vendor="claude", roles=("OC",)),
                                  "eng1": roomconfig.Chair(vendor="claude", roles=("ENG",))}))
        self.enter = mock.patch.object(runner, "ROOT", self.root)
        self.enter.start()
        self.addCleanup(self.enter.stop)

    def call(self, args, who="oc1"):
        return mcp.handle(self.room, who, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "runner", "arguments": args}})["result"]

    def test_non_oc_is_refused(self):
        response = self.call({"op": "status"}, who="eng1")
        self.assertTrue(response["isError"])
        self.assertIn("only an OC holder", response["content"][0]["text"])

    def test_submit_writes_a_request_and_logs_it(self):
        response = self.call({"op": "submit", "verb": "service_query"})
        self.assertFalse(response["isError"], response)
        nonce = response["structuredContent"]["nonce"]
        self.assertTrue((self.root / "inbox" / (nonce + ".json")).is_file())
        self.assertIn("runner submit service_query", str(self.log.since(0)))

    def test_bad_verb_is_refused_as_a_runner_error(self):
        response = self.call({"op": "submit", "verb": "delete_everything"})
        self.assertTrue(response["isError"])
        self.assertIn("unknown verb", response["content"][0]["text"])

    def test_read_reports_pending_before_a_result_exists(self):
        nonce = self.call({"op": "submit", "verb": "service_query"})["structuredContent"]["nonce"]
        response = self.call({"op": "read", "nonce": nonce})
        self.assertEqual(response["structuredContent"], {"pending": True, "nonce": nonce})

    def test_status_reads_count_left(self):
        response = self.call({"op": "status"})
        self.assertEqual(response["structuredContent"], {"count_left": 0})

    def test_run_calls_schtasks_and_reports_its_exit(self):
        with mock.patch.object(runner.subprocess, "run",
                              return_value=mock.Mock(returncode=0)) as run:
            response = self.call({"op": "run"})
        self.assertEqual(response["structuredContent"], {"started": True, "exit_code": 0})
        self.assertEqual(run.call_args[0][0], ["schtasks.exe", "/run", "/tn", runner.TASK])

    def test_unknown_op_is_refused(self):
        response = self.call({"op": "sabotage"})
        self.assertTrue(response["isError"])
        self.assertIn("op must be ask_admin, submit, run, read or status", response["content"][0]["text"])
        self.assertTrue(self.call({"op": "ask_reset", "room": "dune"})["isError"])              # the old op name is gone

    # ---- P45-14 / P45-16: the admin verbs (reset, move) are each spent from one approved Desk ask --------------------------
    def ask(self, verb=RESET, room="dune", who="oc1"):
        args = {"op": "ask_admin", "verb": verb, **({"room": room} if verb == RESET else {})}
        response = self.call(args, who=who)
        self.assertFalse(response["isError"], response)
        return response["structuredContent"]["ask"]

    def decide(self, ask, disposition="approve"):
        writes.desk_answer({"ask": ask, "answers": [{"tag": "A1", "disposition": disposition}]}, self.room.store, self.log)

    def submit(self, ref, verb=RESET, room="dune", who="oc1"):
        body = {"op": "submit", "verb": verb, **({"args": {"room": room}} if verb == RESET else {})}
        return self.call({**body, "ref": ref} if ref is not None else body, who=who)

    def reset(self, ref, room="dune", who="oc1"):
        return self.submit(ref, RESET, room, who)

    def refused(self, response, text):
        self.assertTrue(response["isError"], response)
        self.assertIn(text, response["content"][0]["text"])
        self.assertEqual(list((self.root / "inbox").iterdir()), [])             # a refusal writes no request

    def test_ask_admin_for_a_reset_files_one_decision_ask_to_the_owner_naming_the_verb_and_the_room(self):
        ask = self.ask()
        event = self.log.get(int(ask.split(":")[1]))
        self.assertEqual((event["kind"], event["to"], event["from"]), ("ask", ["jake"], "oc1"))
        self.assertEqual(event["meta"], {"ask_type": "decision", "runner_reset": "dune", "runner_verb": RESET})
        self.assertIn("broker_reset_room", event["body"])
        self.assertIn("room dune", event["body"])
        self.assertTrue(desk.approvable(event))                 # the Desk may answer it approve or deny, nothing else
        self.assertTrue(self.call({"op": "ask_admin", "verb": RESET, "room": "Bad Room"})["isError"])
        self.assertTrue(self.call({"op": "ask_admin", "verb": RESET})["isError"])               # a reset names its room

    def test_ask_admin_for_a_move_names_the_verb_the_fixed_scope_and_what_it_costs_and_takes_no_room(self):
        ask = self.ask(MOVE)
        event = self.log.get(int(ask.split(":")[1]))
        self.assertEqual((event["kind"], event["to"], event["from"]), ("ask", ["jake"], "oc1"))
        self.assertEqual(event["meta"], {"ask_type": "decision", "runner_reset": runner.MOVE_SCOPE, "runner_verb": MOVE})
        self.assertIn("broker_move_registry", event["body"])
        self.assertIn("stop", event["body"])
        self.assertIn("live grants", event["body"])
        self.assertTrue(desk.approvable(event))
        self.assertTrue(self.call({"op": "ask_admin", "verb": MOVE, "room": "dune"})["isError"])

    def test_ask_admin_refuses_every_other_verb_and_a_missing_verb(self):
        for verb in (ACL, "service_query", "broker_update", "selftest", "nothing", None):
            with self.subTest(verb=verb):
                response = self.call({"op": "ask_admin", **({"verb": verb} if verb else {})})
                self.assertTrue(response["isError"])
                self.assertEqual(list(self.log.by_kind("ask")), [])

    def test_a_reset_without_a_ref_or_with_a_foreign_one_is_refused(self):
        self.refused(self.reset(None), "needs ref")
        self.refused(self.reset("room:999999"), "needs ref")
        self.refused(self.reset("not a ref"), "needs ref")
        other = self.log.get(int(self.ask(room="website").split(":")[1]))["id"]
        self.decide(other)
        self.refused(self.reset(other, room="dune"), "needs ref")                 # an approval for another room

    def test_an_approval_is_bound_to_its_verb_in_both_directions(self):
        move_ask, reset_ask = self.ask(MOVE), self.ask(RESET)
        self.decide(move_ask)
        self.decide(reset_ask)
        self.refused(self.reset(move_ask), "needs ref")                           # a move approval cannot spend a reset
        self.refused(self.submit(reset_ask, MOVE), "needs ref")                   # a reset approval cannot spend a move
        self.assertEqual([e for e in self.log.by_kind("runner_submit") if e["meta"].get("ref")], [])

    def test_a_move_needs_its_own_approved_ask_and_is_spent_by_exactly_one_submit(self):
        self.refused(self.submit(None, MOVE), "needs ref")
        ask = self.ask(MOVE)
        self.refused(self.submit(ask, MOVE), "not approved by the owner yet")
        self.decide(ask, "deny")
        self.refused(self.submit(ask, MOVE), "not approved by the owner yet")
        ask = self.ask(MOVE)
        self.decide(ask)
        response = self.submit(ask, MOVE)
        self.assertFalse(response["isError"], response)
        body = json.loads((self.root / "inbox" / (response["structuredContent"]["nonce"] + ".json")).read_text())
        self.assertEqual(body, {"v": 1, "verb": MOVE, "nonce": response["structuredContent"]["nonce"]})
        self.assertEqual(len([e for e in self.log.by_kind("runner_submit") if e["meta"].get("ref") == ask]), 1)
        second = self.submit(ask, MOVE)
        self.assertIn("already spent", second["content"][0]["text"])
        self.assertEqual(len(list((self.root / "inbox").iterdir())), 1)

    def test_the_one_spend_scan_covers_the_admin_verbs_alike(self):
        ask = self.ask(MOVE)
        self.decide(ask)
        self.assertFalse(self.submit(ask, MOVE)["isError"])
        self.assertTrue(self.submit(ask, MOVE)["isError"])
        reset = self.ask(RESET)
        self.decide(reset)
        self.assertFalse(self.reset(reset)["isError"])
        self.assertIn("already spent", self.reset(reset)["content"][0]["text"])

    def test_an_ask_by_another_chair_is_not_this_chairs_approval(self):
        roomconfig.freeze(dataclasses.replace(roomconfig.current(), chairs={
            **roomconfig.current().chairs, "oc2": roomconfig.Chair(vendor="claude", roles=("OC",))}))
        for verb in (RESET, MOVE):
            with self.subTest(verb=verb):
                ask = self.ask(verb, who="oc2")
                self.decide(ask)
                self.refused(self.submit(ask, verb), "needs ref")

    def test_an_unanswered_or_declined_ask_does_not_authorize(self):
        ask = self.ask()
        self.refused(self.reset(ask), "not approved by the owner yet")
        self.decide(ask, "deny")
        self.refused(self.reset(ask), "not approved by the owner yet")

    def test_an_approved_ask_is_spent_by_exactly_one_reset(self):
        ask = self.ask()
        self.decide(ask)
        response = self.reset(ask)
        self.assertFalse(response["isError"], response)
        nonce = response["structuredContent"]["nonce"]
        body = json.loads((self.root / "inbox" / (nonce + ".json")).read_text())
        self.assertEqual((body["verb"], body["args"]), ("broker_reset_room", {"room": "dune"}))
        spent = [e for e in self.log.by_kind("runner_submit") if e["meta"].get("ref") == ask]
        self.assertEqual(len(spent), 1)
        second = self.reset(ask)
        self.assertTrue(second["isError"])
        self.assertIn("already spent", second["content"][0]["text"])
        self.assertEqual(len(list((self.root / "inbox").iterdir())), 1)

    def test_the_acl_check_is_read_only_and_needs_no_approval_and_a_ref_on_it_is_refused(self):
        response = self.submit(None, ACL)
        self.assertFalse(response["isError"], response)
        with_ref = self.submit("room:1", ACL)
        self.assertTrue(with_ref["isError"])
        self.assertIn("ref applies to", with_ref["content"][0]["text"])
        self.assertEqual(len(list((self.root / "inbox").iterdir())), 1)

    def test_ref_and_room_apply_only_where_they_are_handled(self):
        for args in ({"op": "submit", "verb": "service_query", "ref": "room:1"}, {"op": "run", "ref": "room:1"},
                     {"op": "status", "room": "dune"}, {"op": "submit", "verb": "service_query", "room": "dune"}):
            with self.subTest(args=args):
                response = self.call(args)
                self.assertTrue(response["isError"])
                self.assertRegex(response["content"][0]["text"], "ref applies to|only")
        self.assertEqual(list((self.root / "inbox").iterdir()), [])

    def test_the_tool_schema_lists_both_new_verbs_and_the_new_op_and_no_old_one(self):
        schema = mcp.Room.TOOLS["runner"]["properties"]
        self.assertEqual(schema["op"]["enum"], ["ask_admin", "submit", "run", "read", "status"])
        self.assertIn(MOVE, schema["verb"]["enum"])
        self.assertIn(ACL, schema["verb"]["enum"])

    def test_the_stewards_owner_chair_passes_the_same_gate_with_no_role_change(self):
        roomconfig.freeze(dataclasses.replace(roomconfig.current(), chairs={
            **roomconfig.current().chairs, "stew": roomconfig.Chair(vendor="codex", roles=("STEW",))}))
        self.assertFalse(self.call({"op": "status"}, who="stew")["isError"])
        ask = self.ask(who="stew")
        self.decide(ask)
        self.assertFalse(self.reset(ask, who="stew")["isError"])


if __name__ == "__main__":
    unittest.main()
