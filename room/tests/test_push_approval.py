"""P34-3: two displays, one broker decision. Isolated broker, room log and HTTP fixtures only."""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from pushbroker import grants, policy, service, telegram
from room import db, desk, mcp, push_approval, push_client, writes, roomconfig
from room.server import make_server
from room.store import Store, StoreError
from room.tests.test_push_grants import Base, OID


class Fixture(Base):
    def prompted(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        return ask

    def count_grants(self):
        return self.db.db.execute("SELECT COUNT(*) FROM grants").fetchone()[0]


class BrokerDesk(Fixture):
    def test_runtime_scopes_decision_by_authenticated_room_and_rejects_extra_fields(self):
        ask = self.prompted()
        runtime = service.BrokerRuntime.__new__(service.BrokerRuntime)
        runtime.grants = self.g
        body = {"request_id": ask["request_id"], "action": "approve"}
        message = {"op": "approval_decide", "room_id": "r2", "body": body,
                   "actor": {"chair": "jake", "room_id": "r1"}, "deadline": service.time.monotonic() + 10}
        with self.assertRaises(policy.Refused):
            runtime.request(message)
        with self.assertRaises(policy.Refused):
            runtime.request(dict(message, room_id="r1", body=dict(body, source="jake")))
        self.assertEqual(self.count_grants(), 0)
        self.assertEqual(runtime.request(dict(message, room_id="r1"))["status"], "approved")

    def test_desk_then_phone_and_repeated_desk_get_one_grant(self):
        ask = self.prompted()
        first = self.g.decide("r1", ask["request_id"], "approve")
        self.assertEqual(first["status"], "approved")
        self.assertEqual(self.g.decide("r1", ask["request_id"], "deny"), first)
        with self.assertRaises(policy.Refused):
            self.g.consume(ask["request_id"], "approve", 7)
        self.assertEqual(self.count_grants(), 1)
        self.assertEqual(self.g.admit("r1", "acme-org", "repo", OID)["expires_utc"], 1000 + grants.GRANT_S)

    def test_simultaneous_deny_and_approve_have_one_canonical_winner(self):
        ask = self.prompted()
        start = threading.Barrier(3)
        outcomes = []
        def click(action):
            start.wait()
            outcomes.append(self.g.decide("r1", ask["request_id"], action))
        threads = [threading.Thread(target=click, args=(a,)) for a in ("approve", "deny")]
        for thread in threads:
            thread.start()
        start.wait()
        for thread in threads:
            thread.join(3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual(self.count_grants(), int(outcomes[0]["status"] == "approved"))

    def test_phone_first_deny_wins_over_late_desk_approve(self):
        ask = self.prompted()
        self.g.consume(ask["request_id"], "deny", 7)
        self.assertEqual(self.g.decide("r1", ask["request_id"], "approve")["status"], "denied")
        self.assertEqual(self.count_grants(), 0)

    def test_restart_and_scope_change_cancel_cards_without_restoring_authority(self):
        ask = self.prompted()
        restarted = self.make()
        self.assertEqual(restarted.decide("r1", ask["request_id"], "approve")["status"], "approval_cancelled")
        self.assertEqual(restarted.grants, {})
        self.g = restarted
        next_ask = self.prompted()
        self.dirs[self.rooms["r1"]] = (8, 88)
        self.g.sweep()
        self.assertEqual(self.g.decide("r1", next_ask["request_id"], "approve")["status"], "approval_cancelled")
        self.assertEqual(self.count_grants(), 0)

    def test_failed_phone_send_receipt_has_no_desk_row_until_explicit_resend(self):
        ask = self.ask()
        bot = telegram.Bot(self.g, "fixture", 7, api=mock.Mock(return_value={}))
        with self.assertRaises(policy.Refused):
            bot.prompt(ask)
        self.g.prompt_failed(ask["request_id"])
        self.assertEqual(self.db.outbox(), [])
        self.assertIn("delivery failed", self.g.prompt_error("r1"))
        self.assertEqual(self.g.unsent(), [])
        with self.assertRaisesRegex(policy.Refused, "retry will re-send"):
            self.g.admit("r1", "acme-org", "repo", OID)
        bot.api.return_value = {"message_id": 8}
        bot.prompt(self.g.unsent()[0])
        self.assertEqual([json.loads(r["body"])["status"] for r in self.db.outbox()], ["approval_pending"])
        self.assertEqual(self.g.asks[ask["request_id"]]["message_id"], 8)


class RoomDesk(Fixture):
    def setUp(self):
        super().setUp()
        self.log = db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        path = self.dir / "client.json"
        path.write_text(json.dumps({"room_id": "r1", "credential": "isolated"}))
        self.client = push_client.Client(self.log, self.store, "arc", "r1", path, self.transport)

    def transport(self, message):
        op, body = message["op"], message["body"]
        if op == "poll":
            return {"events": [r for r in self.db.outbox() if r["sink"] == "room"], "phone_error": None,
                    "control": self.g.control(message["room_id"])}
        if op == "ack":
            self.db.ack(body["event_id"], body["receipt"])
            return {"acked": body["event_id"]}
        if op == "approval_decide":
            return self.g.decide(message["room_id"], body["request_id"], body["action"])
        if op == "grant_extend":
            runtime = service.BrokerRuntime.__new__(service.BrokerRuntime)
            runtime.grants = self.g
            return runtime.request({key: message[key] for key in ("op", "room_id", "body", "actor", "deadline")})
        raise AssertionError(op)

    def card(self):
        """The ask the push broker card binds its one pending request to (status().asks): the Decision Desk never shows it."""
        self.client.pass_()
        asks = push_approval.status(self.client, self.store)["asks"]
        self.assertEqual(len(asks), 1)
        return self.store.events[next(iter(asks.values()))]

    def answers(self, ask):
        return [e for e in self.store.all_events() if e["kind"] == "answer" and ask["id"] in (e.get("refs") or [])]

    def payload(self, ask, action="approve"):
        return {"ask": ask["id"], "answers": [{"tag": "A1", "disposition": action, "text": ""}]}

    def test_phone_wins_before_room_delivery_one_room_answer_and_no_owner_answer(self):
        pending = self.prompted()
        self.g.consume(pending["request_id"], "deny", 7)
        self.client.pass_()
        self.client.pass_()
        ask = next(e for e in self.store.all_events() if e["kind"] == "ask")
        answers = self.answers(ask)
        self.assertEqual([e["from"] for e in answers], ["room"])
        self.assertIn("denied", answers[0]["body"])
        self.assertEqual(desk.build_answered(self.store.all_events(), "arc", 10), ([], 0))

    def test_the_desk_never_shows_or_numbers_a_push_ask_while_the_card_still_binds_it(self):
        pending = self.prompted()
        ask = self.card()
        self.assertEqual(desk.retag(self.store, ["A9: next"]), ["A1: next"])          # the open push A1 takes no Desk number
        plain = db.record(self.log, self.store, frm="oc", to=["jake"], kind="ask", arc="arc", body="- D1: an ordinary question")
        self.assertEqual([row["id"] for row in desk.build_desk(self.store.all_events())[0]], [plain["id"]])
        self.assertEqual(push_approval.ask_for(self.store, self.client, pending["request_id"])["id"], ask["id"])
        push_approval.answer(self.client, self.payload(ask), ask)
        db.record(self.log, self.store, frm="jake", to=["oc"], kind="answer", arc="arc", refs=[plain["id"]], body="yes",
                  meta={"disposition": "answered"})
        for rows, total in (desk.build_answered(self.store.all_events(), "arc", 10), desk.answered_view(self.log, "arc", 10)):
            self.assertEqual(([row["ask"] for row in rows], total), ([plain["id"]], 1))

    def test_desk_wins_and_phone_prompt_is_edited_to_same_outcome(self):
        self.prompted()
        ask = self.card()
        out = push_approval.answer(self.client, self.payload(ask), ask)
        self.assertEqual(out["status"], "approved")
        self.assertEqual(out["publication"], "published")
        self.assertEqual(out["answered"], [e["id"] for e in self.store.all_events() if e["kind"] == "answer"])
        prompt = next(r for r in self.db.outbox() if r["sink"] == "prompt")
        bot = telegram.Bot(self.g, "fixture", 7, api=mock.Mock())
        bot.settle(json.loads(prompt["body"]))
        self.assertIn("APPROVED", bot.api.call_args.args[2]["text"])
        self.assertEqual(bot.api.call_args.args[2]["reply_markup"]["inline_keyboard"][0][0]["text"], "Add 24 hours")

    def request_surfaces(self, request, ask):
        """P57-6: every place one request id is read, as the plain facts a test can compare: the log's ask, the card's pending ids and ask map,
        the answers that close the ask, the says that name the id, and whether the Desk's own open items still hold it."""
        events = self.store.all_events()
        view = push_approval.status(self.client, self.store)
        return {"ask_ids": [e["meta"]["push_approval"] for e in events if e["kind"] == "ask"],
                "card_pending": [row["request_id"] for row in (view["data"] or {}).get("pending", [])],
                "card_asks": view["asks"],
                "answers": [e["body"] for e in self.answers(ask)],
                "says": [e for e in events if e["kind"] == "say" and request in e["body"]],
                "open_items": desk.open_a_items(ask, self.answers(ask)),
                "on_desk": [row["id"] for row in desk.build_desk(events)[0]]}

    def test_one_request_id_agrees_on_every_surface_after_a_phone_tap(self):
        request = self.prompted()["request_id"]
        ask = self.card()
        before = self.request_surfaces(request, ask)
        self.assertEqual((before["ask_ids"], before["card_pending"], before["card_asks"]), ([request], [request], {request: ask["id"]}))
        self.assertEqual((before["answers"], before["says"], before["on_desk"]), ([], [], []))        # the Desk never shows it
        self.assertEqual(len(before["open_items"]), 1)
        self.assertNotIn("Choose here", ask["body"])
        self.assertIn("Approve or Deny buttons on the phone prompt, or on the cockpit's Push Broker card", ask["body"])
        self.g.consume(request, "approve", 7)                          # the owner taps Approve on the phone
        self.client.pass_()
        after = self.request_surfaces(request, ask)
        self.assertEqual((after["ask_ids"], after["card_pending"]), ([request], []))                 # same id; the card row is gone after one poll
        self.assertEqual(len(after["answers"]), 1)
        self.assertIn(f"Push approval {request}: approved", after["answers"][0])
        self.assertEqual(after["open_items"], [])                                                    # the ask is closed, not left open
        self.assertEqual(len(after["says"]), 1)
        self.assertIn(f"[decision {request}]", after["says"][0]["body"])
        late = push_approval.answer(self.client, self.payload(ask, "deny"), ask)                     # a late card tap reads the phone's outcome
        self.assertEqual(late["status"], "approved")
        self.assertEqual(len(self.request_surfaces(request, ask)["answers"]), 1)

    def test_one_request_id_agrees_on_every_surface_after_a_card_tap(self):
        request = self.prompted()["request_id"]
        ask = self.card()
        out = push_approval.answer(self.client, self.payload(ask), ask)                              # the owner taps Approve on the card
        self.assertEqual(out["status"], "approved")
        now = self.request_surfaces(request, ask)
        self.assertEqual((now["ask_ids"], now["card_pending"]), ([request], []))                     # cleared at once, with no poll
        self.assertEqual(len(now["answers"]), 1)
        self.assertEqual(now["open_items"], [])
        prompt = next(r for r in self.db.outbox() if r["sink"] == "prompt")                          # the phone prompt is queued to show the same outcome
        self.assertEqual(json.loads(prompt["body"])["attempt_id"], request)
        bot = telegram.Bot(self.g, "fixture", 7, api=mock.Mock())
        bot.settle(json.loads(prompt["body"]))
        self.assertIn("APPROVED", bot.api.call_args.args[2]["text"])
        self.client.pass_()                                                                           # the mirror of the same decision adds nothing
        later = self.request_surfaces(request, ask)
        self.assertEqual((len(later["answers"]), later["card_pending"]), (1, []))

    def test_added_time_reaches_the_desk_status_and_the_log_once_and_is_never_a_push_attempt(self):
        request = self.prompted()["request_id"]
        ask = self.card()
        push_approval.answer(self.client, self.payload(ask), ask)
        self.client.pass_()
        self.client.wall = lambda: 4e9                       # one fixed read time, so the attempt rows' ages compare
        before = push_approval.desk_status(self.client, self.store)
        expires = self.g.extend(request, 7)["expires_utc"]
        self.client.pass_()
        self.client.pass_()
        after = push_approval.desk_status(self.client, self.store)
        self.assertEqual(after["data"]["grant"]["expires_utc"], expires)
        self.assertEqual((after["attempts"], after["omitted"]), (before["attempts"], before["omitted"]))
        logged = [e for e in self.store.all_events() if "grant_extended" in (e.get("body") or "")]
        self.assertEqual(len(logged), 1)

    def granted(self):
        request = self.prompted()["request_id"]
        ask = self.card()
        push_approval.answer(self.client, self.payload(ask), ask)
        self.client.pass_()
        return request

    def expiry(self):
        return push_approval.status(self.client, self.store)["data"]["grant"]["expires_utc"]

    def test_a_card_extension_echoes_updates_the_cached_grant_and_is_logged_and_redrawn_once(self):
        request = self.granted()
        shown, held = self.expiry(), self.client._control
        body = {"hours": 4, "expires_utc": shown}
        out = push_approval.extend(self.client, body)
        self.assertEqual(out, {"room": "r1", "hours": 4, "status": "extended", "expires_utc": shown + 4 * 3600})
        self.assertEqual(self.expiry(), out["expires_utc"])                                   # no poll in between
        self.assertEqual((self.client._control["at"], self.client._control["reason"]), (held["at"], held["reason"]))
        again = push_approval.extend(self.client, body)
        self.assertEqual((again["status"], again["reason"]), ("refused", grants.ROOM_ADD_REFUSALS["changed"]))
        redraws = [json.loads(r["body"]) for r in self.db.outbox() if r["sink"] == "prompt" and r["id"] != request + ":prompt"]
        self.assertEqual([row["attempt_id"] for row in redraws], [request])
        self.client.pass_()
        self.client.pass_()
        self.assertEqual(len([e for e in self.store.all_events() if "grant_extended" in (e.get("body") or "")]), 1)

    def test_a_poll_already_in_flight_when_time_is_added_does_not_put_the_old_expiry_back(self):
        self.granted()
        shown = self.expiry()
        real = self.client.transport

        def added_mid_poll(message):
            result = real(message)
            if message["op"] == "poll":
                self.client.transport = real
                push_approval.extend(self.client, {"hours": 4, "expires_utc": shown})
            return result
        self.client.transport = added_mid_poll
        self.client.pass_()
        self.assertEqual(self.expiry(), shown + 4 * 3600)

    def test_an_extension_reply_that_is_lost_or_does_not_match_is_unconfirmed_and_leaves_the_cache(self):
        self.granted()
        shown = self.expiry()
        good = {"status": "extended", "room_id": "r1", "hours": 4, "expires_utc": shown + 4 * 3600}
        for reply in (policy.Refused("private sentinel"), None, {}, dict(good, room_id="r2"), dict(good, hours=24),
                      dict(good, expires_utc=shown + 86400), dict(good, status="other"), {"status": "refused", "room_id": "r1", "hours": 4}):
            with self.subTest(reply=str(reply)):
                kind = "side_effect" if isinstance(reply, Exception) else "return_value"
                with mock.patch.object(self.client, "call", **{kind: reply}) as call, self.assertRaises(writes.RoomError) as caught:
                    push_approval.extend(self.client, {"hours": 4, "expires_utc": shown})
                self.assertEqual((caught.exception.status, caught.exception.detail), (503, push_approval.UNCONFIRMED))
                call.assert_called_once()
        self.assertEqual(self.expiry(), shown)

    def test_a_huge_integer_expiry_passes_both_checks_and_the_broker_adds_nothing(self):
        self.granted()
        shown = self.expiry()
        out = push_approval.extend(self.client, {"hours": 4, "expires_utc": 10 ** 400})
        self.assertEqual((out["status"], out["reason"]), ("refused", grants.ROOM_ADD_REFUSALS["changed"]))
        self.assertEqual(self.expiry(), shown)

    def test_an_extension_body_is_checked_and_an_unknown_key_named_before_the_broker_is_called(self):
        ok = {"hours": 4, "expires_utc": 5.0}
        bad = [([], "takes exactly"), ({"hours": 4}, "takes exactly"), (dict(ok, room="r2"), r"does not handle \['room'\]")]
        bad += [(dict(ok, hours=h), "^hours is 4 or 24$") for h in (5, 4.0, "4", True, None)]
        bad += [(dict(ok, expires_utc=e), "^expires_utc is") for e in (None, True, "5", float("nan"))]
        with mock.patch.object(self.client, "call") as call:
            for body, text in bad:
                with self.subTest(body=str(body)), self.assertRaisesRegex(writes.RoomError, text) as caught:
                    push_approval.extend(self.client, body)
                self.assertEqual(caught.exception.status, 400)
            call.assert_not_called()

    def test_the_extend_route_needs_browser_token_and_exact_origin(self):
        self.granted()
        shown = self.expiry()
        room = mcp.Room(self.store, self.log, "arc")
        room.push_client = self.client
        server = make_server(self.store, "browser-fixture", port=0, room=room)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{server.server_address[1]}"
            server.origin = origin
            body, path = {"hours": 4, "expires_utc": shown}, "/api/push/extend"
            for headers in ({"X-Room-Token": "browser-fixture"},
                            {"X-Room-Token": "browser-fixture", "Origin": "http://foreign"},
                            {"Authorization": "Bearer chair-fixture", "X-Room-Chair": "oc", "Origin": origin}):
                self.assertEqual(self.http(server, body, headers, path)[0], 403)
            self.assertEqual(self.expiry(), shown)
            owner = {"X-Room-Token": "browser-fixture", "Origin": origin}
            status, answered = self.http(server, body, owner, path)
            self.assertEqual((status, answered.get("status"), answered.get("expires_utc")), (200, "extended", shown + 4 * 3600))
            status, answered = self.http(server, dict(body, extra=1), owner, path)
            self.assertEqual(status, 400)
            self.assertIn("extra", answered["detail"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)

    def test_known_decision_with_publication_failure_reconciles(self):
        self.prompted()
        ask = self.card()
        with mock.patch.object(self.store, "upsert_event", side_effect=RuntimeError("fixture publish failure")):
            out = push_approval.answer(self.client, self.payload(ask), ask)
            self.assertEqual((out["status"], out["publication"], out["answered"]), ("approved", "pending", []))
            self.assertEqual(self.count_grants(), 1)
            with self.assertRaisesRegex(policy.Refused, "record: approval publication pending"):
                self.client.pass_()
        db.catch_up(self.log, self.store)
        self.client.pass_()
        self.assertEqual(len(self.answers(ask)), 1)
        self.assertEqual(self.count_grants(), 1)

    def test_lost_decision_reply_is_not_a_false_owner_answer_and_mirror_reconciles(self):
        self.prompted()
        ask = self.card()
        def lost(message):
            self.transport(message)
            raise policy.Refused("lost reply")
        self.client.transport = lost
        with self.assertRaisesRegex(writes.RoomError, "no answer inferred"):
            push_approval.answer(self.client, self.payload(ask), ask)
        self.assertEqual(self.count_grants(), 1)
        self.assertEqual(self.answers(ask), [])
        self.client.transport = self.transport
        self.client.pass_()
        self.assertEqual(len(self.answers(ask)), 1)
        late = push_approval.answer(self.client, self.payload(ask, "deny"), ask)
        self.assertEqual(late["status"], "approved")
        self.assertEqual(self.count_grants(), 1)
        self.assertFalse(any(e["kind"] == "answer" and e["from"] == "jake" for e in self.store.all_events()))

    def test_call_failures_and_invalid_receipts_are_unconfirmed(self):
        self.prompted()
        ask = self.card()
        unsent = policy.Refused("fixture unavailable")
        unsent.unsent = True
        for error in (policy.Refused("fixture lost reply"), unsent):
            with self.subTest(error=str(error)), mock.patch.object(self.client, "call", side_effect=error):
                with self.assertRaisesRegex(writes.RoomError, "unconfirmed") as caught:
                    push_approval.answer(self.client, self.payload(ask), ask)
                self.assertNotIn("awaiting", str(caught.exception))
        with mock.patch.object(self.client, "call", return_value={"status": "approved"}):
            with self.assertRaisesRegex(writes.RoomError, "unconfirmed"):
                push_approval.answer(self.client, self.payload(ask), ask)
        self.assertEqual(self.count_grants(), 0)
        self.assertFalse(any(e["kind"] == "answer" for e in self.store.all_events()))

    def test_lost_room_ack_repeats_delivery_without_a_second_desk_ask(self):
        self.prompted()
        def lost_ack(message):
            if message["op"] == "ack":
                raise policy.Refused("lost room ack")
            return self.transport(message)
        self.client.transport = lost_ack
        with self.assertRaises(policy.Refused):
            self.client.pass_()
        self.client.transport = self.transport
        self.card()
        self.assertEqual(sum(e["kind"] == "ask" for e in self.store.all_events()), 1)

    def test_generic_and_mcp_admin_answers_cannot_grant(self):
        self.prompted()
        ask = self.card()
        with self.assertRaisesRegex(writes.RoomError, "dedicated cockpit"):
            writes.desk_answer(self.payload(ask), self.store, self.log)
        room = mcp.Room(self.store, self.log, "arc")
        cfg = roomconfig.RoomConfig(chairs={"oc": roomconfig.Chair("codex", roles=("OC",), arc="arc")})
        with mock.patch.object(mcp.roomconfig, "current", return_value=cfg):
            for disposition in ("approve", "done", "answered"):
                with self.assertRaises(mcp.ToolError):
                    room._answer("oc", {"ref": ask["id"], "disposition": disposition, "body": "administrative"})
        self.assertEqual(self.count_grants(), 0)

    # G137 P3: the Steward link's decide, run on THIS room's own ask.
    def test_decide_runs_the_desks_own_answer_on_this_rooms_ask_and_echoes_its_own_room_and_request(self):
        pending = self.prompted()
        ask = self.card()
        out = push_approval.decide(self.client, self.store, {"request": pending["request_id"], "action": "approve"})
        self.assertEqual((out["status"], out["publication"], out["room"], out["request"]), ("approved", "published", "r1", pending["request_id"]))
        self.assertEqual(out["answered"], [e["id"] for e in self.answers(ask)])               # the same record the card's button leaves
        self.assertEqual(self.count_grants(), 1)

    def test_decide_deny_grants_nothing_and_a_later_opposite_tap_is_named_not_obeyed(self):
        pending = self.prompted()
        self.card()
        out = push_approval.decide(self.client, self.store, {"request": pending["request_id"], "action": "deny"})
        self.assertEqual(out["status"], "denied")
        late = push_approval.decide(self.client, self.store, {"request": pending["request_id"], "action": "approve"})
        self.assertEqual((late["status"], self.count_grants()), ("denied", 0))                 # the broker's first answer stands; the echo says so

    def test_decide_refuses_by_name_before_the_broker_is_called(self):
        pending = self.prompted()
        self.card()
        request = pending["request_id"]
        with mock.patch.object(self.client, "call") as call:
            for body, status in (({"request": request}, 400), ({"request": request, "action": "approve", "ask": "room:1"}, 400),
                                 ({"request": request, "action": "done"}, 400), ({"request": request, "action": None}, 400),
                                 ({"request": "f" * 32, "action": "approve"}, 404), ({"request": 7, "action": "approve"}, 404), ([], 400)):
                with self.subTest(body=body), self.assertRaises(writes.RoomError) as caught:
                    push_approval.decide(self.client, self.store, body)
                self.assertEqual(caught.exception.status, status)
            with self.assertRaises(writes.RoomError) as caught:
                push_approval.decide(None, self.store, {"request": request, "action": "approve"})
            self.assertEqual(caught.exception.status, 503)
            call.assert_not_called()
        self.assertEqual(self.count_grants(), 0)

    def test_decide_finds_only_this_arcs_ask_to_owner(self):
        pending = self.prompted()
        ask = self.card()
        other = dict(ask, arc="elsewhere")
        with mock.patch.object(self.store, "bucket", return_value=[other, dict(ask, to=["room"])]):
            self.assertIsNone(push_approval.ask_for(self.store, self.client, pending["request_id"]))
        self.assertEqual(push_approval.ask_for(self.store, self.client, pending["request_id"])["id"], ask["id"])
        with mock.patch.object(self.store, "bucket", side_effect=StoreError("evicted")), self.assertRaisesRegex(writes.RoomError, "push asks unavailable"):
            push_approval.ask_for(self.store, self.client, pending["request_id"])

    def http(self, server, payload, headers, path="/api/desk/answer"):
        url = f"http://127.0.0.1:{server.server_address[1]}{path}"
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def test_http_route_needs_browser_token_and_exact_origin_and_echoes_actual_verdict(self):
        self.prompted()
        ask = self.card()
        room = mcp.Room(self.store, self.log, "arc")
        room.push_client = self.client
        server = make_server(self.store, "browser-fixture", port=0, room=room)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{server.server_address[1]}"
            server.origin = origin
            for headers in ({"X-Room-Token": "browser-fixture"},
                            {"X-Room-Token": "browser-fixture", "Origin": "http://foreign"},
                            {"Authorization": "Bearer chair-fixture", "X-Room-Chair": "oc", "Origin": origin}):
                self.assertEqual(self.http(server, self.payload(ask), headers)[0], 403)
            self.assertEqual(self.count_grants(), 0)
            status, body = self.http(server, self.payload(ask), {"X-Room-Token": "browser-fixture", "Origin": origin})
            self.assertEqual((status, body.get("status")), (200, "approved"))
            self.assertEqual(self.count_grants(), 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)

    def test_status_pairs_each_pending_request_with_this_arcs_desk_ask_then_shows_the_grant_and_calls_no_broker(self):
        pending = self.prompted()
        ask = self.card()
        calls = []
        real = self.client.transport
        self.client.transport = lambda message: calls.append(message["op"]) or real(message)
        view = push_approval.status(self.client, self.store)
        self.assertEqual(calls, [])                                                # a status read is cache and store only
        self.assertEqual((view["state"], view["room_id"]), ("observed", "r1"))
        self.assertEqual([row["request_id"] for row in view["data"]["pending"]], [pending["request_id"]])
        self.assertEqual(view["asks"], {pending["request_id"]: ask["id"]})
        self.assertIsNone(view["data"]["grant"])
        push_approval.answer(self.client, self.payload(ask), ask)
        self.client.pass_()
        done = push_approval.status(self.client, self.store)
        self.assertEqual((done["data"]["pending"], done["asks"]), ([], {}))
        self.assertEqual(done["data"]["grant"]["destination"], "acme-org/repo")
        self.assertEqual(done["data"]["grant"]["expires_utc"] - done["data"]["grant"]["approved_utc"], grants.GRANT_S)
        self.assertNotIn("grant_id", json.dumps(done))

    # G144: the status is a cache the 5 s poll refreshes; a decided request must leave it at once, or the card keeps its buttons on a decided ask.
    def seen_with_other_pending(self):
        raw = self.g.control("r1")
        raw["pending"].append(dict(raw["pending"][0], request_id="b" * 32))
        self.client._control_seen({"events": [], "control": raw})
        return [row["request_id"] for row in self.client.control_view()["data"]["pending"]]

    def test_a_decided_request_leaves_the_cached_status_at_once_and_only_that_row_goes(self):
        pending = self.prompted()
        ask = self.card()
        self.assertEqual(self.seen_with_other_pending(), [pending["request_id"], "b" * 32])
        held = self.client._control
        push_approval.answer(self.client, self.payload(ask, "deny"), ask)              # no poll in between
        view = self.client.control_view()
        self.assertEqual([row["request_id"] for row in view["data"]["pending"]], ["b" * 32])
        self.assertEqual((view["state"], view["reason"], view["data"]["grant"]), ("observed", None, None))
        self.assertEqual((self.client._control["at"], view["data"]["broker_now"]), (held["at"], held["data"]["broker_now"]))     # age and clock stay as polled
        self.assertEqual(push_approval.status(self.client, self.store)["data"]["pending"][0]["request_id"], "b" * 32)

    def test_a_terminal_receipt_with_publication_pending_still_clears_the_row(self):
        self.prompted()
        ask = self.card()
        with mock.patch.object(self.store, "upsert_event", side_effect=RuntimeError("fixture publish failure")):
            out = push_approval.answer(self.client, self.payload(ask), ask)
        self.assertEqual(out["publication"], "pending")
        self.assertEqual(self.client.control_view()["data"]["pending"], [])

    def test_an_unconfirmed_or_invalid_receipt_leaves_the_row_pending(self):
        pending = self.prompted()
        ask = self.card()
        for receipt in (policy.Refused("fixture lost reply"), {"status": "approved"},
                        {"attempt_id": pending["request_id"], "room_id": "r1", "status": "approval_pending"}):
            with self.subTest(receipt=str(receipt)):
                patched = mock.patch.object(self.client, "call", **({"side_effect": receipt} if isinstance(receipt, Exception) else {"return_value": receipt}))
                with patched, self.assertRaises(writes.RoomError):
                    push_approval.answer(self.client, self.payload(ask), ask)
                self.assertEqual([row["request_id"] for row in self.client.control_view()["data"]["pending"]], [pending["request_id"]])

    def test_a_poll_already_in_flight_when_the_decision_lands_does_not_put_the_row_back(self):
        self.prompted()
        ask = self.card()
        real = self.client.transport

        def decided_mid_poll(message):
            result = real(message)                                    # the broker's answer to the poll still lists the request
            if message["op"] == "poll":
                self.client.transport = real
                push_approval.answer(self.client, self.payload(ask), ask)      # the decision lands before the poll's answer is used
            return result
        self.client.transport = decided_mid_poll
        self.client.pass_()
        self.assertEqual(self.client.control_view()["data"]["pending"], [])    # the older snapshot was dropped, not published
        self.client.pass_()                                           # the next poll started after the decision and publishes
        view = self.client.control_view()
        self.assertEqual(view["data"]["pending"], [])
        self.assertEqual(view["data"]["grant"]["destination"], "acme-org/repo")
        self.assertEqual(self.count_grants(), 1)

    def test_a_pending_request_with_no_desk_ask_in_this_arc_has_none(self):
        pending = self.prompted()
        self.client._control_seen({"events": [], "control": self.g.control("r1")})      # the broker knows the request; the Desk ask is not mirrored yet
        view = push_approval.status(self.client, self.store)
        self.assertEqual([row["request_id"] for row in view["data"]["pending"]], [pending["request_id"]])
        self.assertEqual(view["asks"], {})
        self.client.pass_()
        other = push_client.Client(self.log, self.store, "other-arc", "r1", self.dir / "client.json", self.transport)
        other._control_seen({"events": [], "control": self.g.control("r1")})
        self.assertEqual(push_approval.status(other, self.store)["asks"], {})            # an ask in arc is not this other arc's ask
        self.assertEqual(len(push_approval.status(self.client, self.store)["asks"]), 1)

    def test_the_status_route_needs_the_room_token_takes_no_query_and_is_this_rooms_alone(self):
        self.prompted()
        self.card()
        room = mcp.Room(self.store, self.log, "arc")
        room.push_client = self.client
        server = make_server(self.store, "browser-fixture", port=0, room=room)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}/api/push/status"

            def get(suffix="", token="browser-fixture"):
                request = urllib.request.Request(base + suffix, headers={"X-Room-Token": token} if token else {})
                try:
                    with urllib.request.urlopen(request, timeout=10) as r:
                        return r.status, json.loads(r.read())
                except urllib.error.HTTPError as error:
                    return error.code, None
            self.assertEqual(get(token=None)[0], 403)
            self.assertEqual(get(token="wrong")[0], 403)
            self.assertEqual(get("?x=1")[0], 400)
            status, body = get()
            self.assertEqual((status, body["state"], len(body["data"]["pending"]), len(body["asks"])), (200, "observed", 1, 1))
            room.push_client = None
            self.assertEqual(get()[0], 503)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)

    def test_request_must_belong_to_authenticated_room_and_have_phone_receipt(self):
        ask = self.ask()
        with self.assertRaises(policy.Refused):
            self.g.decide("r1", ask["request_id"], "approve")
        self.g.prompt_sent(ask["request_id"], 7)
        with self.assertRaises(policy.Refused):
            self.g.decide("r2", ask["request_id"], "approve")
        self.assertEqual(self.count_grants(), 0)


class DeskAttempts(unittest.TestCase):
    """P36-61: the Desk's read of its own room's push attempts. Mirrored broker events in a real store, a transport that must never be called."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.log = db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        self.sent = []
        self.client = push_client.Client(self.log, self.store, "arc", "r1", self.dir / "client.json", lambda message: self.sent.append(message["op"]))
        self.client.wall = lambda: 1_000_000_000.0

    def mirror(self, attempt, result, key="push_attempt", arc="arc", room="r1", ts=None):
        base = {"attempt_id": attempt, "room_id": room, "destination": "acme-org/repo", "commit_oid": "c" * 40}
        event = db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=arc, body="push broker",
                          meta={"event": "push_broker", key: attempt, "result": dict(base, **result)})
        if ts:
            self.store.events[event["id"]]["ts"] = ts
        return event

    def rows(self, **kw):
        return {row["attempt_id"]: row for row in push_approval.attempts(self.client, self.store, **kw)}

    def test_a_terminal_result_beats_its_pending_submission_in_either_arrival_order(self):
        a, b = "a" * 32, "b" * 32
        self.mirror(a, {"status": "pending"}, key="push_submission")
        self.mirror(a, {"status": "refused", "reason": "no live grant"})
        self.mirror(b, {"status": "refused", "reason": "expired"})
        self.mirror(b, {"status": "pending"}, key="push_submission")                        # the pending event arrives after the terminal one
        rows = self.rows()
        self.assertEqual((rows[a]["state"], rows[a]["reason"], rows[a]["meaning"]), ("refused", "no live grant", "not pushed"))
        self.assertEqual((rows[b]["state"], rows[b]["reason"]), ("refused", "expired"))
        self.assertEqual(self.sent, [])                                                       # cache and store only

    def test_only_accepted_or_up_to_date_mean_pushed_and_a_pending_one_is_waiting_with_an_age(self):
        for n, status in enumerate(("accepted", "up-to-date", "approved", "unknown", "failed", "rejected", "a-word-not-listed")):
            self.mirror(str(n) * 32, {"status": status, "reason": "r"})
        self.mirror("9" * 32, {"status": "pending"}, key="push_submission", ts="2001-09-09T01:46:40Z")        # 1_000_000_000 s: now
        rows = self.rows()
        # unknown (the push may exist) and a word nobody listed are never "not pushed": a Desk reading that resubmits
        self.assertEqual([rows[str(n) * 32]["meaning"] for n in range(7)],
                         ["pushed", "pushed", "grant decision", "unknown", "not pushed", "not pushed", "unknown"])
        self.assertEqual((rows["9" * 32]["meaning"], rows["9" * 32]["age_s"], rows["9" * 32]["reason"]), ("waiting", 0.0, None))

    def test_a_terminal_row_without_a_reason_says_so_and_an_unnamed_field_never_leaves(self):
        self.mirror("a" * 32, {"status": "failed", "grant_id": "zz-g1", "credential": "zz-k1", "stderr": "zz-s1"})
        row = self.rows()["a" * 32]
        self.assertEqual(row["reason"], push_approval.NO_REASON)
        self.assertEqual(set(row), {"attempt_id", "state", "commit_oid", "destination", "reason", "age_s", "meaning"})
        self.assertNotRegex(json.dumps(push_approval.desk_status(self.client, self.store)), "zz-")

    def test_a_non_string_broker_value_becomes_none_not_a_leaked_object(self):
        self.mirror("a" * 32, {"status": {"x": 1}, "commit_oid": 7, "destination": ["o/r"], "reason": "r"})
        row = self.rows()["a" * 32]
        self.assertEqual((row["state"], row["commit_oid"], row["destination"], row["meaning"]), (None, None, None, "unknown"))

    def test_another_arc_or_room_is_absent_and_the_limit_applies_after_grouping_newest_first(self):
        self.mirror("a" * 32, {"status": "accepted", "reason": "r"}, arc="other")
        self.mirror("b" * 32, {"status": "accepted", "reason": "r"}, room="r2")
        for n in range(4):
            self.mirror(str(n) * 32, {"status": "pending"}, key="push_submission")
            self.mirror(str(n) * 32, {"status": "accepted", "reason": "r"})                 # two events per attempt: a limit before grouping would show 2
        got = push_approval.attempts(self.client, self.store, limit=3)
        self.assertEqual([r["attempt_id"] for r in got], ["3" * 32, "2" * 32, "1" * 32])
        self.assertNotIn("a" * 32, self.rows())
        self.assertNotIn("b" * 32, self.rows())

    def test_an_old_waiting_row_survives_newer_decided_rows_and_the_cut_is_counted(self):
        old = "f" * 32
        self.mirror(old, {"status": "pending"}, key="push_submission")                      # first seen, so the oldest: the row a plain cut drops
        for n in range(5):
            self.mirror(str(n) * 32, {"status": "accepted", "reason": "r"})
        got = push_approval.attempts(self.client, self.store, limit=3)
        self.assertEqual([r["attempt_id"] for r in got], ["4" * 32, "3" * 32, old])           # budget 3 - 1 waiting = 2 decided, still newest first
        self.assertEqual(got[-1]["meaning"], "waiting")
        view = push_approval.desk_status(self.client, self.store)
        self.assertEqual((len(view["attempts"]), view["omitted"]), (6, 0))                  # the default limit of 20 cuts nothing here

    def test_waiting_rows_over_the_limit_all_show_and_decided_rows_get_no_budget(self):
        for n in range(4):
            self.mirror(str(n) * 32, {"status": "pending"}, key="push_submission")
        self.mirror("a" * 32, {"status": "accepted", "reason": "r"})
        self.mirror("b" * 32, {"status": "refused", "reason": "r"})
        got = push_approval.attempts(self.client, self.store, limit=2)
        self.assertEqual([r["attempt_id"] for r in got], [str(n) * 32 for n in (3, 2, 1, 0)])
        self.assertEqual({r["meaning"] for r in got}, {"waiting"})

    def test_desk_status_counts_only_the_decided_rows_the_limit_cut(self):
        self.mirror("e" * 32, {"status": "pending"}, key="push_submission")
        for n in range(push_approval.ATTEMPT_LIMIT + 3):
            self.mirror(f"{n:032x}", {"status": "accepted", "reason": "r"})
        view = push_approval.desk_status(self.client, self.store)
        ids = [r["attempt_id"] for r in view["attempts"]]
        self.assertEqual((len(ids), view["omitted"]), (push_approval.ATTEMPT_LIMIT, 4))      # 23 decided + 1 waiting: 19 decided fit beside it, 4 are cut
        self.assertIn("e" * 32, ids)
        self.mirror("d" * 32, {"status": "refused", "reason": "r"})                          # one more decided row: the budget is unchanged, the count grows
        again = push_approval.desk_status(self.client, self.store)
        self.assertEqual((len(again["attempts"]), again["omitted"]), (push_approval.ATTEMPT_LIMIT, 5))

    def test_nothing_cut_reads_omitted_zero(self):
        self.mirror("a" * 32, {"status": "accepted", "reason": "r"})
        view = push_approval.desk_status(self.client, self.store)
        self.assertEqual((len(view["attempts"]), view["omitted"]), (1, 0))

    def test_an_unreadable_bucket_fails_named_never_as_zero_attempts(self):
        with mock.patch.object(self.store, "bucket", side_effect=StoreError("evicted")):
            with self.assertRaisesRegex(writes.RoomError, "push attempts unavailable"):
                push_approval.attempts(self.client, self.store)
            with self.assertRaisesRegex(writes.RoomError, "push status unavailable"):       # status() reads the same bucket first
                push_approval.desk_status(self.client, self.store)
