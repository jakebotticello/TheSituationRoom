"""orch#144 S6b: the Steward asks a linked room to push, or to read a remote head, over that room's own broker credential
(room/steward_push.py, the room's /api/steward/{push,remote} routes, the Steward's room_push and room_remote tools).

    python -m unittest room.tests.test_steward_push
"""
import http.client
import json
import pathlib
import tempfile
import threading
import types
import unittest
from unittest import mock

from pushbroker import policy
from room import config, db, mcp, push_client, roomconfig, server, steward, steward_link as link, steward_push as sp
from room.store import Store

RID = "0123456789abcdef0123456789abcdef"
OID = "a" * 40
HEAD = "b" * 40
ATTEMPT = "c" * 32
BODY = {"owner": "Acme", "repo": "Widgets", "commit_oid": OID}
ACK = {"attempt_id": ATTEMPT, "room_id": "alpha", "status": "pending", "destination": "acme/widgets", "commit_oid": OID, "durable": True}


class Ledger:
    """steward_link.once/record_outcome, in memory: the same states, one row per receipt id."""

    def __init__(self):
        self.rows = {}

    def once(self, rid, action, sha):
        row = self.rows.get(rid)
        if row is None:
            self.rows[rid] = {"sha": sha, "done": None}
            return link.NEW, None
        if row["sha"] != sha:
            return link.CHANGED, None
        return (link.PENDING, None) if row["done"] is None else (link.SAME_DONE, row["done"])

    def record(self, rid, outcome, detail):
        self.rows[rid]["done"] = {"outcome": outcome, "detail": detail}


class Client:
    """The push client's three calls the module uses, recorded."""

    def __init__(self, ack=None, error=None, receipt_error=None, head=None):
        self.ack, self.error, self.receipt_error = dict(ACK) if ack is None else ack, error, receipt_error
        self.head = head or {"status": "head", "destination": "acme/widgets", "ref": policy.MAIN, "oid": HEAD}
        self.submitted, self.logged, self.read = [], [], []

    def submit(self, body, actor):
        self.submitted.append((body, actor))
        if self.error:
            raise self.error
        return self.ack

    def receipt(self, result, request=None, actor=None):
        self.logged.append(result)
        if self.receipt_error:
            raise self.receipt_error
        return dict(result, room_receipt="room:7")

    def read_head(self, body, actor):          # the production signature (push_client.Client.read_head): the actor is required
        self.read.append((body, actor))
        if isinstance(self.head, Exception):
            raise self.head
        return self.head


class Target(unittest.TestCase):
    """steward_push.push and .remote with a fake client, an in-memory receipt ledger and a fake bundle builder."""

    def setUp(self):
        self.ledger, self.client, self.built = Ledger(), Client(), []
        steward_room = mock.patch.object(steward, "is_steward_room", return_value=False)
        steward_room.start()
        self.addCleanup(steward_room.stop)
        build = mock.patch.object(sp.push_bundle, "build", side_effect=lambda *a: self.built.append(a))
        build.start()
        self.addCleanup(build.stop)

    def go(self, body=None, rid=RID, client=None):
        return sp.push(self.client if client is None else client, "C:/proj", self.ledger.once, self.ledger.record, rid, BODY if body is None else body)

    def test_a_push_builds_the_bundle_submits_as_the_steward_and_echoes_what_it_understood(self):
        out = self.go()
        self.assertEqual(self.built, [("C:/proj", "widgets", OID)])
        [(sent, actor)] = self.client.submitted
        self.assertEqual(sent, {"owner": "acme", "repo": "widgets", "commit_oid": OID})
        self.assertEqual(actor, {"chair": "steward", "generation": 0, "session": RID})
        self.assertEqual(out, {"receipt": {"id": RID}, "outcome": "submitted", "destination": "acme/widgets", "commit_oid": OID,
                               "ref": policy.MAIN, "status": "pending", "attempt_id": ATTEMPT, "room_receipt": "room:7"})
        self.assertEqual(self.ledger.rows[RID]["done"]["outcome"], "ok")
        self.assertEqual(self.client.logged, [self.client.ack])

    def test_a_fast_forward_names_its_ref_and_expected_head_and_an_absent_expectation_is_its_own_form(self):
        self.go({**BODY, "ref": "refs/heads/feat/x", "expect": {"head": HEAD}})
        self.go({**BODY, "ref": "refs/heads/feat/y", "expect": {"absent": True}}, rid="1" * 32)
        self.assertEqual([s["expect"] for s, _ in self.client.submitted], [{"head": HEAD}, {"absent": True}])
        self.assertEqual([s["ref"] for s, _ in self.client.submitted], ["refs/heads/feat/x", "refs/heads/feat/y"])

    def test_a_body_the_broker_grammar_refuses_is_a_400_before_any_intent_bundle_or_send(self):
        cases = [({**BODY, "force": True}, "force"), ({**BODY, "ref": "refs/tags/v1"}, "ref"), ({"owner": "a", "repo": "b"}, "commit_oid"),
                 ({**BODY, "ref": "refs/heads/feat"}, "expected head"), ({**BODY, "commit_oid": "abc"}, "commit_oid"), ("junk", "object"),
                 ({**BODY, "expect": {"head": HEAD, "x": 1}}, "expect")]
        for body, said in cases:
            with self.subTest(body=body), self.assertRaises(sp.PushError) as caught:
                self.go(body)
            self.assertEqual(caught.exception.status, 400)
            self.assertIn(said, caught.exception.detail)
        self.assertEqual((self.ledger.rows, self.built, self.client.submitted), ({}, [], []))

    def test_a_bad_receipt_id_the_steward_room_and_a_missing_client_stop_before_any_intent(self):
        for rid, status in (("short", 400), (None, 400), (RID.upper(), 400)):
            with self.subTest(rid=rid), self.assertRaises(sp.PushError) as caught:
                self.go(rid=rid)
            self.assertEqual(caught.exception.status, status)
        with mock.patch.object(steward, "is_steward_room", return_value=True), self.assertRaisesRegex(sp.PushError, "nothing for itself"):
            self.go()
        with self.assertRaises(sp.PushError) as caught:
            sp.push(None, "C:/proj", self.ledger.once, self.ledger.record, RID, BODY)
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual((self.ledger.rows, self.built, self.client.submitted), ({}, [], []))

    def test_a_repeat_answers_the_first_outcome_and_sends_nothing_twice(self):
        first = self.go()
        again = self.go()
        self.assertEqual(again, {**first, "repeat": True})
        self.assertEqual((len(self.built), len(self.client.submitted), len(self.client.logged)), (1, 1, 1))

    def test_an_intent_with_no_outcome_is_pending_and_one_receipt_id_for_another_push_is_refused(self):
        with mock.patch.object(sp.push_bundle, "build", side_effect=RuntimeError("died")), self.assertRaises(RuntimeError):
            self.go()                                                # an earlier attempt that died after its intent, before any outcome
        with self.assertRaisesRegex(sp.PushError, "pending.*nothing is re-sent"):
            self.go()
        with self.assertRaisesRegex(sp.PushError, "used for another action"):
            self.go({**BODY, "commit_oid": HEAD})
        self.assertEqual((self.built, self.client.submitted), ([], []))

    def test_a_bundle_that_cannot_be_made_is_a_recorded_refusal_that_replays_without_a_second_build(self):
        with mock.patch.object(sp.push_bundle, "build", side_effect=policy.Refused("push bundle not produced: producer OID is not a commit")):
            with self.assertRaisesRegex(sp.PushError, "not a commit"):
                self.go()
            with self.assertRaisesRegex(sp.PushError, "recorded.*not a commit"):
                self.go()
        self.assertEqual((self.ledger.rows[RID]["done"]["outcome"], self.client.submitted), ("refused", []))

    def test_a_push_the_client_never_sent_is_refused_and_one_that_may_have_left_is_ambiguous_and_never_resent(self):
        self.client.error = push_client.unsent("push not submitted: protected push client unreachable; nothing was sent; report before resubmit")
        with self.assertRaisesRegex(sp.PushError, "nothing was sent"):
            self.go()
        self.client.error = policy.Refused("push acknowledgment unavailable; submission outcome ambiguous; do not resubmit blindly")
        out = self.go(rid="2" * 32)
        self.assertEqual((out["outcome"], self.ledger.rows["2" * 32]["done"]["outcome"]), ("ambiguous", "partial"))
        self.assertIn("never resubmit", out["reason"])
        self.assertNotIn("attempt_id", out)
        self.go(rid="2" * 32)
        self.assertEqual(len(self.client.submitted), 2)

    def test_a_refusal_the_client_marks_unsent_keeps_its_own_reason_and_an_unmarked_one_with_the_same_text_stays_ambiguous(self):
        for n, reason in enumerate(("push room not registered with the broker yet", "push room binding mismatch",
                                    "push room enrollment malformed", "push target refused")):
            self.client.error = push_client.unsent(reason)
            with self.subTest(reason=reason), self.assertRaisesRegex(sp.PushError, reason):
                self.go(rid=str(n) * 32)
            self.assertEqual(self.ledger.rows[str(n) * 32]["done"]["outcome"], "refused")
        for n, text in enumerate(("push not submitted: x", "invalid durable push acknowledgment; outcome ambiguous; no retry")):
            self.client.error = policy.Refused(text)
            with self.subTest(text=text):
                self.assertEqual(self.go(rid=str(n + 5) * 32)["outcome"], "ambiguous")

    def test_a_refusal_whose_record_fails_says_so_in_the_409_and_is_never_replayed(self):
        record = mock.Mock(side_effect=OSError("disk"))
        self.client.error = push_client.unsent("push room binding mismatch")
        with self.assertRaises(sp.PushError) as caught:
            sp.push(self.client, "C:/proj", self.ledger.once, record, RID, BODY)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.detail, "push room binding mismatch; this room's receipt outcome was not recorded: OSError")
        with self.assertRaisesRegex(sp.PushError, "pending.*nothing is re-sent"):
            self.go()
        self.assertEqual(len(self.client.submitted), 1)

    def test_the_real_client_marks_only_local_pre_send_refusals_unsent_and_keeps_a_poll_unmarked(self):
        calls = []
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = pathlib.Path(folder.name) / "push_client.json"
        client = push_client.Client(None, None, "alpha", "alpha", path, transport=lambda message: calls.append(message))
        for content, said in ((None, "not registered"), ({"room_id": "beta", "credential": "x"}, "binding mismatch"),
                              ({"room_id": "alpha", "credential": ""}, "enrollment malformed")):
            if content is not None:
                path.write_text(json.dumps(content), encoding="utf-8")
            with self.subTest(said=said), self.assertRaisesRegex(policy.Refused, said) as caught:
                client.submit({**BODY, "commit_oid": HEAD}, {"chair": "steward"})
            self.assertIs(getattr(caught.exception, "unsent", False), True)
        with self.assertRaises(policy.Refused) as caught:
            client.call("poll", {})
        self.assertFalse(getattr(caught.exception, "unsent", False))
        with self.assertRaises(policy.Refused) as caught:
            client.submit({"owner": "a"}, {})
        self.assertIs(getattr(caught.exception, "unsent", False), True)
        self.assertEqual(calls, [])
        for error, marked in ((push_client.PipeConnectError(OSError("x")), True), (policy.Refused("lost"), False)):
            self.assertIs(getattr(push_client.push_failure(error), "unsent", False), marked)
        forwarded = policy.Refused("room authentication refused")
        forwarded.unforwarded = True
        self.assertIs(push_client.push_failure(forwarded).unsent, True)

    def test_a_broker_refusal_is_logged_in_this_room_and_named_never_a_success(self):
        self.client.ack = {**ACK, "status": "refused", "reason": "approval pending; resubmit after the tap", "completed": True}
        with self.assertRaisesRegex(sp.PushError, f"broker refused: approval pending; resubmit after the tap; attempt {ATTEMPT}"):
            self.go()
        self.assertEqual((len(self.client.logged), self.ledger.rows[RID]["done"]["outcome"]), (1, "refused"))

    def test_a_room_that_could_not_log_the_broker_answer_or_its_receipt_still_reports_the_submitted_attempt(self):
        self.client.receipt_error = policy.Refused("room receipt unavailable; broker attempt x may already be pending/complete; no retry")
        out = self.go()
        self.assertEqual((out["outcome"], out["attempt_id"], "room_receipt" in out), ("submitted", ATTEMPT, False))
        self.assertIn("could not log", out["receipt_error"])
        record = mock.Mock(side_effect=OSError("disk"))
        out = sp.push(Client(), "C:/proj", Ledger().once, record, "3" * 32, BODY)
        self.assertEqual(out["outcome"], "submitted")
        self.assertIn("receipt outcome was not recorded", out["receipt_error"])

    def test_a_remote_read_passes_the_clients_answer_and_refuses_what_it_does_not_handle_by_name(self):
        self.assertEqual(sp.remote(self.client, {"owner": "acme", "repo": "widgets", "ref": policy.MAIN}, RID), self.client.head)
        self.assertEqual(self.client.read, [({"owner": "acme", "repo": "widgets", "ref": policy.MAIN},
                                             {"chair": "steward", "generation": 0, "session": RID})])
        for body, said in (({"owner": "a", "repo": "b", "commit_oid": OID}, "commit_oid"), ({"owner": "a"}, "repo"), ([], "object")):
            with self.subTest(body=body), self.assertRaisesRegex(sp.PushError, said):
                sp.remote(self.client, body, RID)
        with self.assertRaisesRegex(sp.PushError, "receipt id"):
            sp.remote(self.client, {"owner": "acme", "repo": "widgets"}, "")
        self.assertEqual(len(self.client.read), 1)

    def test_a_remote_read_a_broker_refusal_the_steward_room_and_a_missing_client_are_named(self):
        client = Client(head=policy.Refused("room is bound to other/thing"))
        with self.assertRaisesRegex(sp.PushError, "bound to other/thing"):
            sp.remote(client, {"owner": "acme", "repo": "widgets"}, RID)
        with self.assertRaises(sp.PushError) as caught:
            sp.remote(None, {"owner": "acme", "repo": "widgets"}, RID)
        self.assertEqual(caught.exception.status, 503)
        with mock.patch.object(steward, "is_steward_room", return_value=True), self.assertRaisesRegex(sp.PushError, "for itself"):
            sp.remote(self.client, {"owner": "acme", "repo": "widgets"}, RID)

    def test_the_real_push_client_contract_is_pinned_by_autospec_for_both_paths(self):
        auto = mock.create_autospec(push_client.Client, instance=True)           # a call with a signature the real class refuses raises here
        auto.submit.return_value, auto.receipt.return_value = ACK, {**ACK, "room_receipt": "room:7"}
        auto.read_head.return_value = self.client.head
        self.assertEqual(self.go(client=auto)["outcome"], "submitted")
        self.assertEqual(sp.remote(auto, {"owner": "acme", "repo": "widgets"}, RID)["status"], "head")
        self.assertEqual(auto.read_head.call_args.args[1], {"chair": "steward", "generation": 0, "session": RID})

    def test_a_real_client_puts_the_stewards_actor_and_the_normalized_target_in_the_remote_head_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, sent = pathlib.Path(tmp) / "push_client.json", []
            path.write_text(json.dumps({"room_id": "alpha", "credential": "k" * 32}), encoding="utf-8")
            real = push_client.Client(None, None, "ARC", "alpha", path, transport=lambda m: sent.append(m) or self.client.head)
            out = sp.remote(real, {"owner": "Acme", "repo": "Widgets"}, RID)
        [message] = sent
        self.assertEqual((message["op"], message["room_id"], message["actor"], message["body"]),
                         ("remote_head", "alpha", {"chair": "steward", "generation": 0, "session": RID},
                          {"owner": "acme", "repo": "widgets", "ref": policy.MAIN}))
        self.assertEqual(out, self.client.head)

    def test_a_long_broker_reason_still_fits_the_receipt_detail_whole(self):
        self.client.ack = {**ACK, "status": "refused", "reason": "r" * 500}
        with self.assertRaises(sp.PushError):
            self.go()
        detail = self.ledger.rows[RID]["done"]["detail"]
        self.assertLessEqual(len(detail), 200)
        self.assertEqual(json.loads(detail)["outcome"], "refused")


class Routes(unittest.TestCase):
    """The target room (alpha) through the real server: the link bearer first, then the checked body, then steward_push."""
    TOKEN = "s" * 40

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        (self.tmp / "state").mkdir()
        (self.tmp / "state" / "steward_link_in.token").write_text(self.TOKEN, encoding="ascii")
        for patch in (mock.patch.object(config, "ROOM_HOME", self.tmp), mock.patch.object(config, "PROJECT", "alpha"),
                      mock.patch.object(steward, "is_steward_room", return_value=False),
                      mock.patch.object(sp.push_bundle, "build", side_effect=lambda *a: self.built.append(a))):
            patch.start()
            self.addCleanup(patch.stop)
        self.built, self.client = [], Client()
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.start(self.client)

    def start(self, client):
        room = types.SimpleNamespace(log=self.log, store=self.store, arc="ARC", mode=None, phase_ledger=None, seats=None)
        if client is not None:
            room.push_client = client
        self.srv = server.make_server(self.store, "tok", port=0, room=room)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def send(self, path, body=None, token=TOKEN, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        headers = {"Content-Type": "application/json", "X-Steward-Receipt": RID, **({"Authorization": f"Bearer {token}"} if token else {})}
        conn.request("POST", path, raw if raw is not None else json.dumps(body), headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_every_new_route_refuses_a_bad_bearer_the_same_way_before_the_body_or_state_is_read(self):
        before = len(self.store.events)
        for path in ("/api/steward/push", "/api/steward/remote"):
            for token in (None, "", "z" * 40, "tok"):
                with self.subTest(path=path, token=token):
                    self.assertEqual(self.send(path, raw="{not json", token=token), (403, {"error": "refused", "detail": link.REFUSED}))
        self.assertEqual((len(self.store.events), self.built, self.client.submitted, self.client.read), (before, [], [], []))

    def test_a_push_is_one_submission_and_a_repeat_answers_the_first_outcome(self):
        code, out = self.send("/api/steward/push", BODY)
        self.assertEqual((code, out["outcome"], out["receipt"], out["attempt_id"]), (200, "submitted", {"id": RID}, ATTEMPT))
        self.assertEqual(self.built, [(config.PROJECT_DIR, "widgets", OID)])
        code, again = self.send("/api/steward/push", BODY)
        self.assertEqual((code, again["repeat"], again["attempt_id"]), (200, True, ATTEMPT))
        self.assertEqual((len(self.client.submitted), len(self.built)), (1, 1))

    def test_a_refusal_keeps_its_status_and_reason_and_an_unhandled_key_is_named_before_any_intent(self):
        self.client.ack = {**ACK, "status": "refused", "reason": "approval pending; resubmit after the tap"}
        code, out = self.send("/api/steward/push", BODY)
        self.assertEqual(code, 409)
        self.assertIn("approval pending", out["detail"])
        code, out = self.send("/api/steward/push", {**BODY, "workspace": "C:/x"})
        self.assertEqual(code, 400)
        self.assertIn("workspace", out["detail"])
        self.assertEqual(len(self.client.submitted), 1)

    def test_a_remote_read_echoes_the_receipt_and_the_head_and_a_room_without_a_push_client_is_503(self):
        code, out = self.send("/api/steward/remote", {"owner": "acme", "repo": "widgets"})
        self.assertEqual((code, out["receipt"], out["status"], out["oid"]), (200, {"id": RID}, "head", HEAD))
        self.assertEqual(self.client.read[-1][1], {"chair": "steward", "generation": 0, "session": RID})       # the actor reaches read_head
        code, out = self.send("/api/steward/remote", {"owner": "acme", "repo": "widgets", "force": 1})
        self.assertEqual((code, "force" in out["detail"]), (400, True))
        self.start(None)
        for path in ("/api/steward/push", "/api/steward/remote"):
            self.assertEqual(self.send(path, BODY)[0], 503)


TOML = '[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n[chairs.eng]\nvendor = "codex"\nroles = ["ENG"]\narc = "T_arc"\n'
PUSH = {"room": "alpha", **BODY}
GOOD = {"outcome": "submitted", "destination": "acme/widgets", "commit_oid": OID, "ref": policy.MAIN, "status": "pending", "attempt_id": ATTEMPT}
HEADS = {"status": "head", "destination": "acme/widgets", "ref": policy.MAIN, "oid": HEAD}


class Tools(unittest.TestCase):
    """room_push and room_remote on the Steward room, the link client mocked: admission first, the named target checked, the echo repeated."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        was = roomconfig.freeze(roomconfig.parse(TOML))
        self.addCleanup(roomconfig.freeze, was)
        for patch in (mock.patch.object(steward, "is_steward_room", return_value=True),):
            patch.start()
            self.addCleanup(patch.stop)
        self.reply = {}
        calls = mock.patch.object(link, "call", side_effect=lambda room, endpoint, body=None, receipt_id=None, **kw:
                                  (200, {"receipt": {"id": receipt_id}, **self.reply}, receipt_id))
        self.fake = calls.start()
        self.addCleanup(calls.stop)

    def use(self, name, chair="oc", **over):
        base = PUSH if name == "room_push" else {"room": "alpha", "owner": "Acme", "repo": "Widgets"}
        return self.room.call(chair, name, {**base, **over})

    def summaries(self):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "steward_call"]

    def test_nothing_is_called_outside_the_steward_room_or_by_anyone_but_the_oc(self):
        for name in ("room_push", "room_remote"):
            with self.subTest(name=name, case="not the steward room"), mock.patch.object(steward, "is_steward_room", return_value=False), \
                    self.assertRaisesRegex(mcp.ToolError, "only the Steward room"):
                self.use(name)
            with self.subTest(name=name, case="not the OC"), self.assertRaisesRegex(mcp.ToolError, "current OC holder"):
                self.use(name, chair="eng")
        self.fake.assert_not_called()

    def test_room_push_sends_the_fixed_endpoint_and_exactly_the_named_target_and_keeps_the_outcome_word(self):
        self.reply = {**GOOD, "ref": "refs/heads/feat/x"}
        out = self.use("room_push", receipt_id=RID, ref="refs/heads/feat/x", expect={"head": HEAD})
        [call] = self.fake.call_args_list
        self.assertEqual((call.args[0], call.args[1], call.kwargs["receipt_id"]), ("alpha", "push", RID))
        self.assertEqual(call.args[2], {"owner": "Acme", "repo": "Widgets", "commit_oid": OID, "ref": "refs/heads/feat/x", "expect": {"head": HEAD}})
        self.assertEqual((out["receipt_id"], out["answer"]["outcome"], out["answer"]["attempt_id"]), (RID, "submitted", ATTEMPT))
        self.assertEqual({k: self.summaries()[-1]["meta"][k] for k in ("kind", "outcome")}, {"kind": "push", "outcome": "submitted"})

    def test_the_real_push_and_remote_answers_keep_their_outcome_word_through_the_actual_caller(self):
        """orch#176: sp.push's and sp.remote's own dicts are the 200 room_push and room_remote's actual _steward_result reads (b82f6c5's 500
        was an answer the echo accepted and the outcome arm could not read)."""
        ledger, client, ambiguous = Ledger(), Client(), Client(error=policy.Refused("push acknowledgment unavailable; submission outcome ambiguous"))

        def real(client, rid):
            with mock.patch.object(steward, "is_steward_room", return_value=False), mock.patch.object(sp.push_bundle, "build"):
                return sp.push(client, "C:/proj", ledger.once, ledger.record, rid, BODY)
        for label, outcome, rid, answer in (("sent", "submitted", RID, real(client, RID)), ("repeat", "submitted", RID, real(client, RID)),
                                            ("ambiguous", "ambiguous", "2" * 32, real(ambiguous, "2" * 32))):
            self.reply = answer
            with self.subTest(label=label):
                result = self.use("room_push", receipt_id=rid)
                self.assertEqual((result["answer"]["outcome"], result["receipt_id"]), (outcome, rid))
                self.assertEqual({k: self.summaries()[-1]["meta"][k] for k in ("kind", "outcome")}, {"kind": "push", "outcome": outcome})
        with mock.patch.object(steward, "is_steward_room", return_value=False):
            self.reply = sp.remote(client, {"owner": "acme", "repo": "widgets"}, RID)        # the route adds only the receipt id, which this fake adds too
        result = self.use("room_remote")
        self.assertEqual((result["answer"]["status"], self.summaries()[-1]["meta"]["outcome"]), ("head", "read"))

    def test_an_ambiguous_answer_keeps_its_word_and_the_summary_never_carries_the_target(self):
        self.reply = {"outcome": "ambiguous", "destination": "acme/widgets", "commit_oid": OID, "ref": policy.MAIN, "reason": "may have reached the broker"}
        self.assertEqual(self.use("room_push")["answer"]["outcome"], "ambiguous")
        self.assertEqual(self.summaries()[-1]["meta"]["outcome"], "ambiguous")
        self.assertNotIn(OID, json.dumps(self.summaries()[-1]))

    def test_a_200_that_does_not_repeat_what_was_named_or_lacks_the_submission_proof_is_unknown_never_a_success(self):
        wrong = [{}, {"receipt": {"id": "f" * 32}, **GOOD}, {**GOOD, "destination": "other/thing"}, {**GOOD, "commit_oid": HEAD},
                 {**GOOD, "ref": "refs/heads/other"}, {**GOOD, "outcome": "refused"}, {**GOOD, "outcome": "unknown"},
                 {**GOOD, "status": "refused"}, {**GOOD, "status": "queued"}, {k: v for k, v in GOOD.items() if k != "status"},
                 {**GOOD, "attempt_id": "short"}, {**GOOD, "attempt_id": ATTEMPT.upper()}, {**GOOD, "attempt_id": 5},
                 {k: v for k, v in GOOD.items() if k != "attempt_id"},
                 {"outcome": "ambiguous", "destination": "acme/widgets", "commit_oid": OID, "ref": policy.MAIN}]
        for answer in wrong:
            with self.subTest(answer=answer):
                self.reply = answer
                with self.assertRaisesRegex(mcp.ToolError, "without the expected receipt echo.*reconcile in that room's log, do not rerun"):
                    self.use("room_push", receipt_id=RID)
                self.assertEqual(self.summaries()[-1]["meta"]["outcome"], "unverified reply")

    def test_room_remote_reads_one_ref_and_a_wrong_or_partial_answer_is_unknown(self):
        self.reply = HEADS
        out = self.use("room_remote")
        self.assertEqual((self.fake.call_args.args[1], self.fake.call_args.args[2]), ("remote", {"owner": "Acme", "repo": "Widgets"}))
        self.assertEqual((out["answer"]["status"], out["answer"]["oid"], self.summaries()[-1]["meta"]["outcome"]), ("head", HEAD, "read"))
        for answer in (HEADS | {"oid": "zz"}, {k: v for k, v in HEADS.items() if k != "oid"}, HEADS | {"status": "weird"},
                       HEADS | {"ref": "refs/heads/other"}, HEADS | {"destination": "x/y"}, {"status": "failed", "destination": "acme/widgets", "ref": policy.MAIN}):
            with self.subTest(answer=answer):
                self.reply = answer
                with self.assertRaisesRegex(mcp.ToolError, "without the expected receipt echo"):
                    self.use("room_remote")
        self.reply = {"status": "failed", "destination": "acme/widgets", "ref": policy.MAIN, "reason": "timeout"}
        self.assertEqual(self.use("room_remote")["answer"]["reason"], "timeout")
        self.reply = {"status": "absent", "destination": "acme/widgets", "ref": policy.MAIN}
        self.assertEqual(self.use("room_remote")["answer"]["status"], "absent")
        with self.assertRaisesRegex(mcp.ToolError, "ref"):
            self.use("room_remote", ref="refs/tags/v1")

    def test_a_cut_reply_names_the_receipt_id_and_is_never_replayed(self):
        with mock.patch.object(link, "call", side_effect=link.StewardLinkError("timeout", "room alpha gave no answer within 90 s (push response)")) as call, \
                self.assertRaises(mcp.ToolError) as caught:
            self.use("room_push")
        sent = call.call_args.kwargs["receipt_id"]
        self.assertRegex(sent, r"[0-9a-f]{32}")
        self.assertIn(f"receipt_id {sent}", str(caught.exception))
        self.assertIn("never replayed automatically", str(caught.exception))
        self.assertEqual(self.summaries()[-1]["meta"]["outcome"], "failed: timeout")

    def test_room_push_checks_the_target_with_the_brokers_grammar_before_any_call(self):
        for over, said in (({"commit_oid": "abc"}, "commit_oid"), ({"ref": "refs/heads/feat"}, "expected head"), ({"ref": "refs/tags/v"}, "ref"),
                           ({"repo": "a b"}, "destination"), ({"expect": {"head": "zz"}}, "commit_oid|expect")):
            with self.subTest(over=over), self.assertRaisesRegex(mcp.ToolError, said):
                self.use("room_push", **over)
        self.fake.assert_not_called()
