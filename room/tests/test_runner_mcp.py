"""The `runner` MCP tool (room/mcp.py): OC-only, and a thin, faithful wrapper of room/runner.py."""
import dataclasses
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import db, desk, mcp, roomconfig, runner, writes
from room.store import Store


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
        self.assertIn("op must be ask_reset, submit, run, read or status", response["content"][0]["text"])

    # ---- P45-14: broker_reset_room is spent from one approved Desk ask --------------------------------------------------
    def ask(self, room="dune", who="oc1"):
        response = self.call({"op": "ask_reset", "room": room}, who=who)
        self.assertFalse(response["isError"], response)
        return response["structuredContent"]["ask"]

    def decide(self, ask, disposition="approve"):
        writes.desk_answer({"ask": ask, "answers": [{"tag": "A1", "disposition": disposition}]}, self.room.store, self.log)

    def reset(self, ref, room="dune", who="oc1"):
        body = {"op": "submit", "verb": "broker_reset_room", "args": {"room": room}}
        return self.call({**body, "ref": ref} if ref is not None else body, who=who)

    def refused(self, response, text):
        self.assertTrue(response["isError"], response)
        self.assertIn(text, response["content"][0]["text"])
        self.assertEqual(list((self.root / "inbox").iterdir()), [])             # a refusal writes no request

    def test_ask_reset_files_one_decision_ask_to_the_owner_naming_the_verb_and_the_room(self):
        ask = self.ask()
        event = self.log.get(int(ask.split(":")[1]))
        self.assertEqual((event["kind"], event["to"], event["from"]), ("ask", ["jake"], "oc1"))
        self.assertEqual(event["meta"], {"ask_type": "decision", "runner_reset": "dune"})
        self.assertIn("broker_reset_room", event["body"])
        self.assertIn("room dune", event["body"])
        self.assertTrue(desk.approvable(event))                 # the Desk may answer it approve or deny, nothing else
        self.assertTrue(self.call({"op": "ask_reset", "room": "Bad Room"})["isError"])

    def test_a_reset_without_a_ref_or_with_a_foreign_one_is_refused(self):
        self.refused(self.reset(None), "needs ref")
        self.refused(self.reset("room:999999"), "needs ref")
        self.refused(self.reset("not a ref"), "needs ref")
        other = self.log.get(int(self.ask("website").split(":")[1]))["id"]
        self.decide(other)
        self.refused(self.reset(other, room="dune"), "needs ref")                 # an approval for another room

    def test_an_ask_by_another_chair_is_not_this_chairs_approval(self):
        roomconfig.freeze(dataclasses.replace(roomconfig.current(), chairs={
            **roomconfig.current().chairs, "oc2": roomconfig.Chair(vendor="claude", roles=("OC",))}))
        ask = self.ask(who="oc2")
        self.decide(ask)
        self.refused(self.reset(ask), "needs ref")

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

    def test_ref_and_room_apply_only_where_they_are_handled(self):
        for args in ({"op": "submit", "verb": "service_query", "ref": "room:1"}, {"op": "run", "ref": "room:1"},
                     {"op": "status", "room": "dune"}, {"op": "submit", "verb": "service_query", "room": "dune"}):
            with self.subTest(args=args):
                response = self.call(args)
                self.assertTrue(response["isError"])
                self.assertRegex(response["content"][0]["text"], "ref applies to|only")
        self.assertEqual(list((self.root / "inbox").iterdir()), [])

    def test_the_stewards_owner_chair_passes_the_same_gate_with_no_role_change(self):
        roomconfig.freeze(dataclasses.replace(roomconfig.current(), chairs={
            **roomconfig.current().chairs, "stew": roomconfig.Chair(vendor="codex", roles=("STEW",))}))
        self.assertFalse(self.call({"op": "status"}, who="stew")["isError"])
        ask = self.ask(who="stew")
        self.decide(ask)
        self.assertFalse(self.reset(ask, who="stew")["isError"])


if __name__ == "__main__":
    unittest.main()
