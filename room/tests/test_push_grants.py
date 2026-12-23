"""Per-room destination grants (P21-7): scope, dedup, revocation and expiry, on isolated clocks and files."""
import json
import pathlib
import sqlite3
import tempfile
import unittest
from unittest import mock

from pushbroker import grants, policy, store, telegram

OID = "a" * 40
OID2 = "b" * 40
A, B = "C:\\work\\alpha", "C:\\work\\beta"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.clock = [100.0]
        self.utc = [1000.0]
        self.db = store.Store(self.dir / "audit.db", now=lambda: self.clock[0], utc=lambda: self.utc[0])
        self.addCleanup(self.db.close)
        self.rooms = {"r1": A, "r2": B}
        self.dirs = {A: (1, 11), B: (1, 22)}
        self.accounts = {"acct1": {"owner": "Acme-Org", "fp": "k1"}}
        self.refs = {}
        self.write_registry()
        self.reg = grants.Registry(self.dir / "rooms.json", lambda: self.clock[0])
        self.g = self.make()

    def make(self):
        return grants.Grants(self.db, self.reg, lambda: self.accounts, lambda path: self.dirs[path], lambda room: self.refs.get(room, ()))

    def write_registry(self, rooms=None):
        rooms = self.rooms if rooms is None else rooms
        raw = {"version": 1, "rooms": {k: {"id": k, "project_dir": v} for k, v in rooms.items()}}
        (self.dir / "rooms.json").write_text(json.dumps(raw), encoding="utf-8")

    def reload(self):
        self.clock[0] += grants.POLL_S
        self.reg.refresh(force=True)

    def ask(self, room="r1", repo="repo", oid=OID):
        with self.assertRaisesRegex(policy.Refused, "^approval pending; resubmit after the tap$"):
            self.g.admit(room, "acme-org", repo, oid)
        return [a for a in self.g.unsent() if a["scope"].room_id == room][-1]

    def approve(self, room="r1", repo="repo"):
        ask = self.ask(room, repo)
        self.g.prompt_sent(ask["request_id"], 7)
        return self.g.consume(ask["request_id"], "approve", 7)


class Asks(Base):
    def test_ask_dedups_on_scope_and_ignores_commit_and_digest(self):
        first = self.ask(oid=OID)
        self.write_registry(dict(self.rooms, r3="C:\\work\\gamma"))  # an unrelated room: digest changes
        self.dirs["C:\\work\\gamma"] = (1, 33)
        self.reload()
        self.ask(oid=OID2)
        self.assertEqual([a["request_id"] for a in self.g.unsent()], [first["request_id"]])
        self.assertEqual(self.g.unsent()[0]["first_oid"], OID)

    def test_two_rooms_same_destination_get_two_asks(self):
        self.ask("r1")
        self.ask("r2")
        self.assertEqual(len(self.g.unsent()), 2)

    def test_cap_of_five_pending(self):
        for n in range(5):
            self.rooms["x%d" % n] = "C:\\work\\x%d" % n
            self.dirs[self.rooms["x%d" % n]] = (2, n)
        self.rooms["x5"] = "C:\\work\\x5"
        self.dirs["C:\\work\\x5"] = (2, 5)
        self.write_registry()
        self.reload()
        for n in range(5):
            self.ask("x%d" % n)
        with self.assertRaisesRegex(policy.Refused, "too many pending approvals"):
            self.g.admit("x5", "acme-org", "repo", OID)

    def test_a_deny_records_and_the_same_scope_may_ask_again_at_once(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.g.consume(ask["request_id"], "deny", 7)
        self.assertEqual(self.g.outcome(ask["request_id"], "r1")["status"], "denied")
        again = self.ask("r1", oid=OID2)                                  # same clock: no wait after a deny
        self.assertNotEqual(again["request_id"], ask["request_id"])
        self.assertEqual(self.g.grants, {})
        with self.assertRaisesRegex(policy.Refused, "^approval pending; resubmit after the tap$"):
            self.g.admit("r1", "acme-org", "repo", OID2)                  # a second admit dedups onto the same ask
        self.assertEqual([a["request_id"] for a in self.g.unsent() if a["scope"].room_id == "r1"], [again["request_id"]])
        self.assertEqual(self.g.outcome(ask["request_id"], "r1")["status"], "denied")    # the old decision stands
        self.ask("r2")                                                    # another room is unaffected

    def test_failed_delivery_keeps_the_ask_and_the_next_push_resends_it_once(self):
        ask = self.ask()
        self.g.prompt_failed(ask["request_id"])
        self.assertEqual(self.g.unsent(), [])  # no retry of its own
        self.assertIn("delivery failed", self.g.prompt_error("r1"))
        with self.assertRaisesRegex(policy.Refused, "^approval prompt delivery failed; retry will re-send$"):
            self.g.admit("r1", "acme-org", "repo", OID2)
        self.assertEqual([a["request_id"] for a in self.g.unsent()], [ask["request_id"]])  # same ask, deduplicated
        self.assertIsNone(self.g.prompt_error("r1"))
        self.assertEqual(len(self.g.asks), 1)

    def test_ask_window_and_single_use(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        with self.assertRaises(policy.Refused):
            self.g.consume(ask["request_id"], "approve", 8)  # wrong message
        self.g.consume(ask["request_id"], "approve", 7)
        with self.assertRaises(policy.Refused):
            self.g.consume(ask["request_id"], "approve", 7)  # single use

    def test_tap_after_window_is_refused(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.clock[0] += grants.ASK_S
        with self.assertRaisesRegex(policy.Refused, "^approval expired or mismatched$"):
            self.g.consume(ask["request_id"], "approve", 7)

    def test_the_window_is_thirty_minutes_from_the_ask(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.clock[0] += 20 * 60                                # past the old 10-minute window
        self.assertEqual(self.g.consume(ask["request_id"], "approve", 7)["scope"].room_id, "r1")
        late = self.ask("r2")
        self.g.prompt_sent(late["request_id"], 8)
        self.clock[0] += 30 * 60                                # exactly 1800 s after this ask was made
        with self.assertRaisesRegex(policy.Refused, "^approval expired or mismatched$"):
            self.g.consume(late["request_id"], "approve", 8)

    def test_unknown_owner_room_and_bad_claim_are_refused_by_name(self):
        with self.assertRaisesRegex(policy.Refused, "owner has no enrolled credential"):
            self.g.admit("r1", "someone-else", "repo", OID)
        with self.assertRaisesRegex(policy.Refused, "room not in registry"):
            self.g.admit("nope", "acme-org", "repo", OID)
        with self.assertRaisesRegex(policy.Refused, "invalid GitHub destination"):
            self.g.admit("r1", "acme-org", "../x", OID)


class Decisions(Base):
    """The owner's tap is one room-sink outbox row, committed with the decision itself (P21-69)."""

    def rows(self):
        return [r for r in self.db.outbox() if r["sink"] == "room" and json.loads(r["body"])["status"] != "approval_pending"]

    def test_legacy_outbox_migration_preserves_receipts(self):
        path = self.dir / "legacy.db"
        with sqlite3.connect(path) as connection:
            connection.execute("CREATE TABLE outbox(id TEXT PRIMARY KEY,attempt TEXT,sink TEXT,body TEXT,receipt TEXT)")
            connection.execute("INSERT INTO outbox VALUES('old','old','prompt','{}','7')")
        connection.close()
        legacy = store.Store(path)
        self.addCleanup(legacy.close)
        row = legacy.db.execute("SELECT receipt,delivery_error FROM outbox WHERE id='old'").fetchone()
        self.assertEqual(tuple(row), ("7", None))
        self.assertEqual(legacy.outbox(), [])

    def tap(self, ask, *, message=7, callback="callback", sender=7):
        return {"id": callback, "from": {"id": sender}, "data": "approve:" + ask["request_id"],
                "message": {"message_id": message, "chat": {"id": 7, "type": "private"}}}

    def bot(self):
        return telegram.Bot(self.g, "fixture-token", 7, api=mock.Mock())

    def test_an_approval_and_a_denial_each_queue_one_room_row_keyed_by_the_request_id(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.g.consume(ask["request_id"], "approve", 7)
        (row,) = self.rows()
        body = json.loads(row["body"])
        self.assertEqual((row["id"], row["attempt"]), (ask["request_id"] + ":room", ask["request_id"]))
        self.assertEqual(body, dict(attempt_id=ask["request_id"], room_id="r1", status="approved", destination="acme-org/repo",
                                    commit_oid=OID, reason="approved for 24 hours", completed_utc=1000.0))
        denied = self.ask("r2")
        self.g.prompt_sent(denied["request_id"], 8)
        self.g.consume(denied["request_id"], "deny", 8)
        self.assertEqual([json.loads(r["body"])["status"] for r in self.rows()], ["approved", "denied"])
        self.assertEqual([r["sink"] for r in self.db.outbox() if not r["id"].endswith((":approval", ":prompt"))], ["room", "room"])
        self.assertEqual(sum(r["sink"] == "prompt" for r in self.db.outbox()), 2)

    def test_a_refused_callback_is_mirrored_but_a_decided_replay_is_not(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        bot = self.bot()
        refused = self.tap(ask, message=8)
        self.assertFalse(bot.callback(refused))
        (row,) = self.rows()
        result = json.loads(row["body"])
        self.assertEqual((result["request_id"], result["status"], result["reason_code"]),
                         (ask["request_id"], "approval_refused", "message_mismatch"))
        self.assertNotEqual(result["attempt_id"], ask["request_id"])
        self.assertEqual([r["sink"] for r in self.db.outbox()], ["room", "room", "phone"])
        self.assertFalse(bot.callback(refused))
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.g.grants, {})
        accepted = self.tap(ask, callback="new-tap")
        self.assertTrue(bot.callback(accepted))
        self.assertEqual(len(self.rows()), 2)
        grant = self.g.admit("r1", "acme-org", "repo", OID)
        self.assertEqual(self.g.admit("r1", "acme-org", "repo", OID2)["grant_id"], grant["grant_id"])
        self.assertFalse(bot.callback(accepted))
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(bot.api.call_args.args[2]["text"], "Already approved for 24 hours; the Desk must explicitly resubmit the push.")

    def test_failed_callback_edit_is_durable_and_not_retried(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        bot = self.bot()
        def api(token, method, params):
            if method == "editMessageText":
                raise policy.Refused("fixture outage")
            return {}
        bot.api.side_effect = api
        self.assertTrue(bot.callback(self.tap(ask)))
        row = self.db.db.execute("SELECT receipt,delivery_error FROM outbox WHERE id=?",
                                 (ask["request_id"] + ":prompt",)).fetchone()
        self.assertEqual(tuple(row), (None, "prompt_edit_failed"))
        self.assertEqual(sum(c.args[1] == "editMessageText" for c in bot.api.call_args_list), 1)
        self.assertFalse(any(r["sink"] == "prompt" for r in self.db.outbox()))
        self.assertIsNotNone(self.db.prompt_error("r1"))
        self.assertEqual(len(self.g.grants), 1)

    def test_a_scope_refusal_burns_the_ask_and_mirrors_a_consumed_request(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.rooms["r1"] = "C:\\work\\moved"
        self.dirs["C:\\work\\moved"] = (1, 99)
        self.write_registry()
        self.reload()
        self.assertFalse(self.bot().callback(self.tap(ask)))
        self.assertTrue(self.g.asks[ask["request_id"]]["consumed"])
        self.assertEqual(json.loads(self.rows()[0]["body"])["status"], "approval_cancelled")
        self.assertEqual(json.loads(self.rows()[0]["body"])["reason"], "scope changed")
        self.assertEqual(self.g.grants, {})

    def test_expiry_is_specific_only_when_no_other_state_explains_the_refusal(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.clock[0] += grants.ASK_S
        bot = self.bot()
        self.assertFalse(bot.callback(self.tap(ask)))
        self.assertEqual(json.loads(self.rows()[0]["body"])["status"], "approval_expired")
        self.assertEqual(bot.api.call_args.args[2]["text"], "Approval expired; the Desk must explicitly resubmit for a new ask.")
        self.assertFalse(bot.callback(self.tap(ask, message=8, callback="ambiguous")))
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.g.grants, {})

    def test_swept_expiry_keeps_the_specific_callback_reason(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.clock[0] += grants.ASK_S
        self.g.sweep()
        bot = self.bot()
        self.assertFalse(bot.callback(self.tap(ask)))
        self.assertTrue(self.g.asks[ask["request_id"]]["consumed"])
        self.assertEqual(json.loads(self.rows()[0]["body"])["status"], "approval_expired")
        self.assertEqual(bot.api.call_args.args[2]["text"], "Approval expired; the Desk must explicitly resubmit for a new ask.")
        self.assertEqual([r["sink"] for r in self.db.outbox()], ["room", "room"])
        self.assertEqual(self.g.grants, {})

    def test_swept_scope_change_keeps_the_specific_callback_reason(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.dirs[A] = (5, 55)
        self.g.sweep()
        bot = self.bot()
        self.assertFalse(bot.callback(self.tap(ask)))
        self.assertTrue(self.g.asks[ask["request_id"]]["consumed"])
        self.assertEqual(json.loads(self.rows()[0]["body"])["reason"], "scope changed")
        self.assertEqual(bot.api.call_args.args[2]["text"], "Approval cancelled; the Desk must review and explicitly resubmit for a new ask.")
        self.assertEqual([r["sink"] for r in self.db.outbox()], ["room", "room", "prompt"])
        self.assertEqual(self.g.grants, {})

    def test_strangers_and_unknown_requests_get_no_row_or_specific_phone_text(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        bot = self.bot()
        wrong_chat = self.tap(ask)
        wrong_chat["message"]["chat"]["id"] = 8
        for tap in (self.tap(ask, sender=8), wrong_chat, self.tap(dict(ask, request_id="f" * 32))):
            self.assertFalse(bot.callback(tap))
            self.assertEqual(bot.api.call_args.args[2]["text"], "Refused: expired or mismatched")
        self.assertEqual([json.loads(r["body"])["status"] for r in self.db.outbox()], ["approval_pending"])

    def test_processing_failure_is_durable_deduplicated_and_requires_a_new_tap(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        bot = self.bot()
        tap = self.tap(ask)
        with mock.patch.object(self.g, "_grant", side_effect=sqlite3.OperationalError("private details")) as grant:
            self.assertFalse(bot.callback(tap))
            self.assertFalse(bot.callback(tap))
            self.assertEqual(grant.call_count, 1)
        result = json.loads(self.rows()[0]["body"])
        self.assertEqual(result["reason_code"], "processing_failed")
        self.assertNotIn("private details", self.rows()[0]["body"])
        self.assertEqual(self.g.grants, {})
        self.assertFalse(self.g.asks[ask["request_id"]]["consumed"])
        self.assertTrue(bot.callback(self.tap(ask, callback="explicit-new-tap")))
        self.assertEqual(telegram.summary(self.rows()[0]["body"]),
                         "Push approval refused: acme-org/repo aaaaaaaaaaaa (room r1) — "
                         + grants.CALLBACK_REFUSALS["processing_failed"])

    def test_a_fixed_refusal_code_is_used_without_echoing_the_exception(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        error = policy.Refused("private details")
        error.reason_code = "expired"
        with mock.patch.object(self.g, "consume", side_effect=error):
            self.assertFalse(self.bot().callback(self.tap(ask)))
        result = json.loads(self.rows()[0]["body"])
        self.assertEqual(result["reason_code"], "expired")
        self.assertNotIn("private details", self.rows()[0]["body"])

    def test_a_failed_decision_write_leaves_the_ask_tappable_with_no_grant_and_no_row(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        with self.db.db:                                                                  # the key the row needs is taken: the write fails
            self.db.db.execute("INSERT INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)", (ask["request_id"] + ":room", "x", "room", "{}"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.g.consume(ask["request_id"], "approve", 7)
        self.assertFalse(self.g.asks[ask["request_id"]]["consumed"])
        self.assertEqual(self.g.grants, {})
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM grants").fetchone()[0], 0)
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM bindings").fetchone()[0], 0)
        with self.assertRaises(sqlite3.IntegrityError):                                  # a denial hits the same wall and records nothing
            self.g.consume(ask["request_id"], "deny", 7)
        self.assertFalse(self.g.asks[ask["request_id"]]["consumed"])
        with self.db.db:
            self.db.db.execute("DELETE FROM outbox")
        self.assertIn("r1", self.g.consume(ask["request_id"], "approve", 7)["scope"].room_id)    # the second tap works


class Rerequest(Base):
    """P23-237: a timed-out prompt gets one Re-request button; the tap re-files the same scope as a fresh ask and grants nothing."""

    def setUp(self):
        super().setUp()
        self.bot = telegram.Bot(self.g, "fixture-token", 7, api=mock.Mock())

    def tap(self, ask, *, message=7, callback="cb", data="rerequest:"):
        return {"id": callback, "from": {"id": 7}, "data": data + ask["request_id"],
                "message": {"message_id": message, "chat": {"id": 7, "type": "private"}}}

    def expired(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.clock[0] += grants.ASK_S
        self.g.sweep()
        return ask

    def answer(self):
        return self.bot.api.call_args_list[-1].args[2]["text"]

    def test_an_expired_prompt_is_edited_once_to_a_single_re_request_button(self):
        ask = self.expired()
        (shown,) = self.g.expired_prompts()
        self.bot.expire_prompt(shown)
        method, params = self.bot.api.call_args.args[1:]
        self.assertEqual(method, "editMessageText")
        self.assertEqual(params["reply_markup"]["inline_keyboard"], [[{"text": "Re-request", "callback_data": "rerequest:" + ask["request_id"]}]])
        self.assertIn("After a broker restart this button no longer works", params["text"])
        self.assertEqual(self.g.expired_prompts(), [])

    def test_a_live_prompt_and_an_unsent_one_get_no_re_request_edit(self):
        self.ask()
        self.assertEqual(self.g.expired_prompts(), [])
        self.clock[0] += grants.ASK_S
        self.g.sweep()
        self.assertEqual(self.g.expired_prompts(), [])          # never shown to the owner, so nothing on the owner's phone to edit

    def test_the_tap_files_one_fresh_ask_for_the_same_scope_and_grants_nothing(self):
        ask = self.expired()
        self.assertTrue(self.bot.callback(self.tap(ask)))
        self.assertEqual(self.answer(), "Recorded")
        (fresh,) = self.g.unsent()
        self.assertNotEqual(fresh["request_id"], ask["request_id"])
        self.assertEqual((fresh["scope"], fresh["first_oid"]), (ask["scope"], OID))
        self.assertGreater(fresh["expires"], self.clock[0])
        self.assertEqual(self.g.grants, {})
        self.assertEqual([json.loads(r["body"])["status"] for r in self.db.outbox()], ["approval_pending", "approval_expired"])
        edit = [c.args[2] for c in self.bot.api.call_args_list if c.args[1] == "editMessageText"][-1]
        self.assertEqual(edit["reply_markup"]["inline_keyboard"], [])
        self.assertIn("re-requested", edit["text"])

    def test_a_second_tap_on_the_same_prompt_is_refused(self):
        ask = self.expired()
        self.assertTrue(self.bot.callback(self.tap(ask)))
        self.assertFalse(self.bot.callback(self.tap(ask, callback="cb2")))
        self.assertEqual(self.answer(), grants.RE_REFUSALS["again"])
        self.assertEqual(len(self.g.unsent()), 1)

    def test_a_tap_before_expiry_or_on_a_decided_ask_is_refused_by_name(self):
        live = self.ask()
        self.g.prompt_sent(live["request_id"], 7)
        self.assertFalse(self.bot.callback(self.tap(live)))
        self.assertEqual(self.answer(), grants.RE_REFUSALS["pending"])
        self.g.consume(live["request_id"], "deny", 7)
        self.assertFalse(self.bot.callback(self.tap(live, callback="cb2")))
        self.assertEqual(self.answer(), grants.RE_REFUSALS["decided"])
        self.assertEqual(self.g.unsent(), [])

    def test_a_timed_out_ask_the_sweeper_has_not_marked_yet_still_re_requests(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.clock[0] += grants.ASK_S                               # past expiry, no sweep
        self.assertTrue(self.bot.callback(self.tap(ask)))
        self.assertEqual(self.g.expired_prompts(), [])              # the "re-requested" edit is not rewritten back to a Re-request button

    def test_a_refused_pre_sweep_tap_still_gets_its_normal_expiry_button(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.clock[0] += grants.ASK_S
        self.dirs[A] = (5, 55)
        self.assertFalse(self.bot.callback(self.tap(ask)))
        self.assertEqual([a["request_id"] for a in self.g.expired_prompts()], [ask["request_id"]])

    def test_a_room_reset_revokes_a_timed_out_ask_whose_button_is_still_on_the_phone(self):
        ask = self.expired()
        self.bot.expire_prompt(self.g.expired_prompts()[0])
        self.g.reset_room("r1")
        self.assertFalse(self.bot.callback(self.tap(ask)))
        self.assertEqual(self.answer(), grants.RE_REFUSALS["decided"])
        self.assertEqual(self.g.unsent(), [])

    def test_the_poll_offset_moves_before_a_malformed_update_is_dispatched(self):
        self.bot.api = mock.Mock(return_value=[{"update_id": 5, "callback_query": {"message": "x", "from": "y", "data": "approve:" + "0" * 32}}])
        with self.assertRaises(AttributeError):
            self.bot.poll()
        self.assertEqual(self.bot.offset, 6)                        # the next getUpdates skips it instead of replaying it

    def test_a_different_message_or_sender_is_refused(self):
        ask = self.expired()
        self.assertFalse(self.bot.callback(self.tap(ask, message=8)))
        self.assertEqual(self.answer(), grants.RE_REFUSALS["message"])
        other = self.tap(ask)
        other["from"] = {"id": 99}
        self.assertFalse(self.bot.callback(other))
        self.assertEqual(self.g.unsent(), [])

    def test_a_changed_scope_is_refused_and_files_nothing(self):
        ask = self.expired()
        self.dirs[A] = (5, 55)
        self.assertFalse(self.bot.callback(self.tap(ask)))
        self.assertEqual(self.answer(), grants.RE_REFUSALS["scope"])
        self.assertEqual(self.g.unsent(), [])

    def test_a_newer_live_ask_or_a_live_grant_refuses_it(self):
        ask = self.expired()
        newer = self.ask()                                          # the Desk resubmitted meanwhile
        self.assertFalse(self.bot.callback(self.tap(ask)))
        self.assertEqual(self.answer(), grants.RE_REFUSALS["live"])
        self.g.prompt_sent(newer["request_id"], 8)
        self.g.consume(newer["request_id"], "approve", 8)
        self.assertFalse(self.bot.callback(self.tap(ask, callback="cb2")))
        self.assertEqual(self.answer(), grants.RE_REFUSALS["granted"])

    def test_after_a_broker_restart_the_old_button_is_refused_by_name(self):
        ask = self.expired()
        self.bot = telegram.Bot(self.make(), "fixture-token", 7, api=mock.Mock())
        self.assertFalse(self.bot.callback(self.tap(ask)))
        self.assertEqual(self.answer(), grants.RE_REFUSALS["gone"])


class Scope(Base):
    def test_tap_on_a_changed_relevant_scope_is_refused_and_invalidates_the_ask(self):
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.dirs[A] = (9, 99)  # directory identity changed
        with self.assertRaisesRegex(policy.Refused, "^approval expired or mismatched$"):
            self.g.consume(ask["request_id"], "approve", 7)
        self.assertEqual(self.g.grants, {})
        with self.assertRaises(policy.Refused):
            self.g.lookup_pending(ask["request_id"])

    def test_unrelated_room_added_revokes_nothing(self):
        grant = self.approve()
        self.write_registry(dict(self.rooms, r3="C:\\work\\gamma"))
        self.dirs["C:\\work\\gamma"] = (1, 33)
        self.reload()
        before = self.reg.digest
        self.g.sweep()
        self.assertEqual(self.g.verify(grant["grant_id"], "r1")["grant_id"], grant["grant_id"])
        self.assertIsNotNone(before)

    def test_digest_change_alone_revokes_nothing(self):
        grant = self.approve()
        raw = json.loads((self.dir / "rooms.json").read_text())
        raw["rooms"]["r2"]["note"] = "other room edited"
        (self.dir / "rooms.json").write_text(json.dumps(raw), encoding="utf-8")
        digest = self.reg.digest
        self.reload()
        self.assertNotEqual(self.reg.digest, digest)
        self.g.verify(grant["grant_id"], "r1")

    def test_relevant_changes_revoke(self):
        cases = {
            "workspace": lambda: (self.rooms.__setitem__("r1", "C:\\work\\moved"), self.dirs.__setitem__("C:\\work\\moved", (1, 11)),
                                  self.write_registry()),
            "directory": lambda: self.dirs.__setitem__(A, (5, 55)),
            "room removed": lambda: self.write_registry({"r2": B}),
            "account": lambda: self.accounts.__setitem__("acct1", {"owner": "Other", "fp": "k1"}),
        }
        for label, change in cases.items():
            with self.subTest(label):
                self.setUp()
                grant = self.approve()
                change()
                self.reload()
                with self.assertRaisesRegex(policy.Refused, "^grant revoked: "):
                    self.g.verify(grant["grant_id"], "r1")
                self.assertNotIn("r1", self.g.grants)

    def test_credential_replacement_revokes_by_name(self):
        grant = self.approve()
        self.accounts["acct1"]["fp"] = "k2"
        with self.assertRaisesRegex(policy.Refused, "account removed or credential replaced"):
            self.g.verify(grant["grant_id"], "r1")

    def test_the_enrolled_branches_are_frozen_in_the_tap(self):
        self.refs["r1"] = ("refs/heads/osprey",)
        ask = self.ask()
        self.assertEqual(ask["scope"].refs, ("refs/heads/osprey",))
        self.g.prompt_sent(ask["request_id"], 7)
        grant = self.g.consume(ask["request_id"], "approve", 7)
        self.assertEqual(grant["scope"].refs, ("refs/heads/osprey",))
        self.assertNotEqual(grant["scope"].hash(), grants.Scope(*[getattr(grant["scope"], f) for f in
                            ("room_id", "owner", "repo", "account", "workspace", "directory_id")]).hash())

    def test_an_old_tap_cannot_gain_a_newly_enrolled_branch_or_keep_a_removed_one(self):
        for label, after in (("added", ("refs/heads/osprey", "refs/heads/backup")), ("removed", ()), ("swapped", ("refs/heads/other",))):
            with self.subTest(label):
                self.setUp()
                self.refs["r1"] = ("refs/heads/osprey",)
                grant = self.approve()
                self.refs["r1"] = after
                with self.assertRaisesRegex(policy.Refused, "^grant revoked: scope changed$"):
                    self.g.verify(grant["grant_id"], "r1")
                self.assertNotIn("r1", self.g.grants)

    def test_a_tap_or_sweep_after_the_enrollment_changed_burns_the_ask(self):
        self.refs["r1"] = ("refs/heads/osprey",)
        ask = self.ask()
        self.g.prompt_sent(ask["request_id"], 7)
        self.refs["r1"] = ()
        with self.assertRaisesRegex(policy.Refused, "^approval expired or mismatched$"):
            self.g.consume(ask["request_id"], "approve", 7)
        self.assertEqual(self.g.grants, {})
        self.refs["r1"] = ("refs/heads/osprey",)
        second = self.ask()
        self.refs["r1"] = ("refs/heads/osprey", "refs/heads/backup")
        self.g.sweep()
        with self.assertRaises(policy.Refused):
            self.g.lookup_pending(second["request_id"])

    def test_another_rooms_enrollment_revokes_nothing(self):
        grant = self.approve()
        self.refs["r2"] = ("refs/heads/osprey",)
        self.g.verify(grant["grant_id"], "r1")

    def test_sweep_invalidates_a_pending_ask_whose_scope_changed(self):
        ask = self.ask()
        self.dirs[A] = (5, 55)
        self.g.sweep()
        self.assertEqual(self.g.unsent(), [])
        with self.assertRaises(policy.Refused):
            self.g.lookup_pending(ask["request_id"])


class Registry(Base):
    def test_invalid_registry_refuses_admission_and_dispatch_by_name(self):
        grant = self.approve()
        (self.dir / "rooms.json").write_text("{not json", encoding="utf-8")
        self.reload()
        self.assertIsNotNone(self.reg.last_good)
        for call in (lambda: self.g.admit("r1", "acme-org", "repo", OID), lambda: self.g.verify(grant["grant_id"], "r1")):
            with self.assertRaisesRegex(policy.Refused, "^room registry invalid; admission refused$"):
                call()
        self.write_registry()
        self.reload()
        self.g.verify(grant["grant_id"], "r1")  # a valid snapshot decides again; the grant survived

    def test_no_registry_at_all(self):
        (self.dir / "rooms.json").unlink()
        self.reload()
        with self.assertRaisesRegex(policy.Refused, "^no room registry$"):
            self.g.admit("r1", "acme-org", "repo", OID)

    def test_parse_rejects_bad_snapshots(self):
        good = {"version": 1, "rooms": {"r1": {"id": "r1", "project_dir": A}}}
        grants.parse_registry(json.dumps(good).encode())
        bad = [dict(good, version=2), {"version": 1, "rooms": []},
               {"version": 1, "rooms": {"R1": {"id": "R1", "project_dir": A}}},
               {"version": 1, "rooms": {"r1": {"id": "r2", "project_dir": A}}},
               {"version": 1, "rooms": {"r1": {"id": "r1", "project_dir": "rel\\path"}}},
               {"version": 1, "rooms": {"r1": {"id": "r1", "project_dir": "C:\\work\\..\\x"}}}]
        for case in bad:
            with self.subTest(case=case), self.assertRaisesRegex(policy.Refused, "invalid"):
                grants.parse_registry(json.dumps(case).encode())

    def test_shared_project_dir_between_rooms_is_allowed(self):
        self.write_registry({"r1": A, "r2": A})
        self.reload()
        self.assertEqual(self.reg.rooms["r2"], A)


class Grant(Base):
    def test_grant_admits_without_a_tap_then_expires_at_24h_with_no_renewal(self):
        grant = self.approve()
        self.assertEqual(self.g.admit("r1", "acme-org", "repo", OID2)["grant_id"], grant["grant_id"])
        self.assertEqual(grant["expires_utc"], 1000.0 + grants.GRANT_S)
        self.clock[0] += grants.GRANT_S - 1
        self.reg.refresh(force=True)
        self.g.admit("r1", "acme-org", "repo", OID)  # inside: no tap, no extension
        self.clock[0] += 1
        self.reg.refresh(force=True)
        with self.assertRaisesRegex(policy.Refused, "^grant expired; fresh ask on next push$"):
            self.g.admit("r1", "acme-org", "repo", OID)

    def test_live_grant_refuses_a_second_ask_for_the_same_key(self):
        self.approve()
        self.g.admit("r1", "acme-org", "repo", OID)
        self.assertEqual(self.g.unsent(), [])

    def test_one_destination_per_room_never_silently_rebinds(self):
        self.approve()
        with self.assertRaisesRegex(policy.Refused, "^room is bound to acme-org/repo$"):
            self.g.admit("r1", "acme-org", "other", OID)

    def test_binding_survives_restart_and_reset_room_clears_it(self):
        self.approve()
        again = self.make()
        with self.assertRaisesRegex(policy.Refused, "^room is bound to acme-org/repo$"):
            again.admit("r1", "acme-org", "other", OID)
        again.reset_room("r1")
        with self.assertRaisesRegex(policy.Refused, "^approval pending"):
            again.admit("r1", "acme-org", "other", OID)

    def row(self, grant):
        r = self.db.db.execute("SELECT state, reason FROM grants WHERE grant_id=?", (grant["grant_id"],)).fetchone()
        return r["state"], r["reason"]

    def test_a_restart_restores_a_grant_that_reproves_itself_with_its_wall_clock_life(self):
        grant = self.approve()
        self.clock[0] += 3600
        self.utc[0] += 3600                                       # an hour of downtime counts against the 24 h
        again = self.make()
        restored = again.grants["r1"]
        self.assertEqual((restored["grant_id"], restored["scope"], restored["expires_utc"]),
                         (grant["grant_id"], grant["scope"], grant["expires_utc"]))
        self.assertEqual(restored["until"], self.clock[0] + grants.GRANT_S - 3600)
        self.assertEqual(self.row(grant), ("live", None))
        self.assertEqual(again.admit("r1", "acme-org", "repo", OID)["grant_id"], grant["grant_id"])
        self.assertEqual(again.unsent(), [])

    def test_a_grant_extended_twice_is_past_48_h_of_total_age_and_still_restores(self):
        grant = self.approve()
        request = self.g.grants["r1"]["request_id"]
        self.clock[0] += 10 * 3600
        self.utc[0] += 10 * 3600
        self.g.extend(request, 7)                                 # hour 10: +24 h on 14 h remaining
        self.clock[0] += 20 * 3600
        self.utc[0] += 20 * 3600
        self.g.extend(request, 7)                                 # hour 30: +24 h on 18 h remaining
        approved = self.g.grants["r1"]["approved_utc"]
        self.assertEqual(self.g.grants["r1"]["expires_utc"], approved + 72 * 3600)
        again = self.make()                                       # 42 h remain: the remainder is what is bounded
        self.assertEqual(again.grants["r1"]["grant_id"], grant["grant_id"])
        self.assertEqual(again.grants["r1"]["expires_utc"], approved + 72 * 3600)
        self.assertEqual(self.row(grant), ("live", None))

    def test_the_restored_grant_is_the_original_asks_grant_so_its_add_time_paths_still_work(self):
        grant = self.approve()
        again = self.make()
        stub = again.asks[again.grants["r1"]["request_id"]]
        self.assertTrue(stub["consumed"])
        self.assertEqual((stub["message_id"], stub["first_oid"], stub["grant_id"]), (7, OID, grant["grant_id"]))
        self.assertEqual(again.unsent(), [])                      # a stub is never sent or shown as pending
        self.assertEqual(again.control("r1")["pending"], [])
        self.assertEqual(again.grant_expiry(stub["request_id"]), grant["expires_utc"])
        with self.assertRaisesRegex(policy.Refused, "Add time refused"):
            again.extend(stub["request_id"], 8)                    # another message's tap
        wanted = grant["expires_utc"] + 86400
        self.assertEqual(again.extend(stub["request_id"], 7)["expires_utc"], wanted)
        self.assertEqual(again.grants["r1"]["expires_utc"], wanted)
        with self.assertRaisesRegex(policy.Refused, "at most 48 hours"):
            again.extend_room("r1", 4, wanted)                     # the 48 h ceiling holds across the restart

    def test_a_restored_grant_is_revoked_by_the_same_rules_as_any_other(self):
        grant = self.approve()
        again = self.make()
        self.dirs[A] = (1, 99)                                    # the workspace identity changed while it was down
        with self.assertRaisesRegex(policy.Refused, "grant revoked: scope changed"):
            again.admit("r1", "acme-org", "repo", OID)
        self.assertEqual(self.row(grant), ("revoked", "scope changed"))
        again = self.make()
        self.dirs[A] = (1, 11)
        self.assertEqual(again.grants, {})                        # a revoked row never comes back

    def test_a_restored_grant_ends_on_reset_room_and_on_expiry(self):
        grant = self.approve()
        again = self.make()
        again.reset_room("r1")
        self.assertEqual((again.grants, self.row(grant)), ({}, ("revoked", "room reset")))
        other = self.approve("r2")
        later = self.make()
        self.clock[0] += grants.GRANT_S
        self.utc[0] += grants.GRANT_S
        with self.assertRaisesRegex(policy.Refused, "grant expired"):
            later.admit("r2", "acme-org", "repo", OID)
        self.assertEqual(self.row(other), ("ended", "expired"))

    def refused(self, grant, why, asks=True):
        again = self.make()
        self.assertEqual(again.grants, {}, why)
        self.assertEqual(again.asks, {})
        self.assertEqual(self.row(grant), ("ended", "restore refused: " + why))
        if asks:                                                  # the next push files a new ask, as with no grant at all
            with self.assertRaisesRegex(policy.Refused, "approval pending"):
                again.admit("r1", "acme-org", "repo", OID)

    def edit(self, grant, **columns):
        with self.db.db:
            for name, value in columns.items():
                self.db.db.execute("UPDATE grants SET " + name + "=? WHERE grant_id=?", (value, grant["grant_id"]))

    def test_a_row_that_does_not_reprove_itself_ends_by_name_and_the_next_push_asks(self):
        for label, why, tamper in (
                ("old format", "format", lambda g: self.edit(g, format=None)),
                ("other format", "format", lambda g: self.edit(g, format=grants.GRANT_FORMAT + 1)),
                ("bad request id", "malformed fields", lambda g: self.edit(g, request_id="nope")),
                ("bad oid", "malformed fields", lambda g: self.edit(g, first_oid="z" * 40)),
                ("text message id", "malformed fields", lambda g: self.edit(g, message_id="seven")),     # "7" would be stored as the integer 7
                ("no fingerprint", "malformed fields", lambda g: self.edit(g, fp=None)),
                ("missing key fingerprint", "malformed fields", lambda g: self.edit(g, fp="missing")),
                ("no key", "malformed fields", lambda g: self.edit(g, key=None)),
                ("no times", "malformed fields", lambda g: self.edit(g, approved_utc=None)),
                ("nan time", "malformed fields", lambda g: self.edit(g, expires_utc=float("nan"))),
                ("expires before approval", "lifetime bound", lambda g: self.edit(g, approved_utc=g["expires_utc"] + 1)),
                ("over 48 h", "lifetime bound", lambda g: self.edit(g, expires_utc=g["expires_utc"] + 2 * grants.GRANT_S)),
                ("clock before the approval", "clock before approval", lambda g: self.utc.__setitem__(0, self.utc[0] - 3 * grants.GRANT_S)),
                ("expired", "expired", lambda g: self.utc.__setitem__(0, g["expires_utc"])),
                ("another binding", "binding", lambda g: self.edit(g, key="r1:acme-org/other")),
                ("bad room in key", "binding", lambda g: self.edit(g, key="R1:acme-org/repo")),
                ("changed scope hash", "scope or credential changed", lambda g: self.edit(g, scope_hash="0" * 64)),
                ("replaced credential", "scope or credential changed", lambda g: self.edit(g, fp="k0")),
                ("workspace identity", "scope or credential changed", lambda g: self.dirs.__setitem__(A, (1, 99))),
                ("enrolled refs", "scope or credential changed", lambda g: self.refs.__setitem__("r1", ("refs/heads/x",))),
                ("account gone", "owner has no enrolled credential", lambda g: self.accounts.clear()),
                ("room left the registry", "room not in registry", lambda g: self.write_registry({"r2": B}) or self.reg.refresh(force=True))):
            with self.subTest(label):
                self.setUp()
                grant = self.approve()
                tamper(grant)
                # with no credential or no registry row nothing can be asked either: the push gets that named refusal instead
                self.refused(grant, why, asks=why not in ("owner has no enrolled credential", "room not in registry"))

    def test_an_unbound_room_is_not_restored(self):
        grant = self.approve()
        with self.db.db:
            self.db.db.execute("DELETE FROM bindings")
        self.refused(grant, "binding")

    def test_a_bad_or_missing_registry_restores_nothing_and_a_raise_inside_a_row_ends_only_that_row(self):
        grant = self.approve()
        (self.dir / "rooms.json").write_text("{", encoding="utf-8")
        self.reg = grants.Registry(self.dir / "rooms.json", lambda: self.clock[0])
        self.refused(grant, grants.INVALID, asks=False)
        self.setUp()
        grant = self.approve()
        (self.dir / "rooms.json").unlink()
        self.reg = grants.Registry(self.dir / "rooms.json", lambda: self.clock[0])
        self.refused(grant, "no room registry", asks=False)
        self.setUp()
        grant = self.approve()
        self.dirs = None                                          # the identity read raises something unexpected
        self.refused(grant, "room workspace unavailable", asks=False)

    def test_one_bad_row_does_not_stop_another_room_from_being_restored(self):
        bad, good = self.approve("r1"), self.approve("r2")
        self.edit(bad, format=None)
        again = self.make()
        self.assertEqual(list(again.grants), ["r2"])
        self.assertEqual((self.row(bad), self.row(good)), (("ended", "restore refused: format"), ("live", None)))

    def test_a_restart_still_cancels_every_pending_ask(self):
        self.ask()
        again = self.make()
        self.assertEqual(again.asks, {})
        self.assertEqual(again.unsent(), [])

    def test_verify_refuses_a_replaced_or_revoked_grant(self):
        grant = self.approve()
        self.g.revoke(grant["grant_id"])
        with self.assertRaisesRegex(policy.Refused, "original approval grant changed"):
            self.g.verify(grant["grant_id"], "r1")
        row = self.db.db.execute("SELECT state, reason FROM grants").fetchone()
        self.assertEqual((row["state"], row["reason"]), ("revoked", "admin revoke"))

    def test_state_reports_active_expired_revoked_and_not_admitted(self):
        grant = self.approve()
        gid = grant["grant_id"]
        self.assertEqual(self.g.state(gid, "r1"), "active")
        self.assertEqual(self.g.state(None, "r1"), "not-admitted")
        self.clock[0] += grants.GRANT_S
        self.assertEqual(self.g.state(gid, "r1"), "expired")
        self.reg.refresh(force=True)
        with self.assertRaises(policy.Refused):
            self.g.verify(gid, "r1")
        self.assertEqual(self.g.state(gid, "r1"), "expired")  # ended with reason expired
        other = self.approve()
        self.g.revoke()
        self.assertEqual(self.g.state(other["grant_id"], "r1"), "revoked")

    def test_control_is_one_rooms_grant_and_unconsumed_asks_with_the_brokers_own_times_and_no_ids(self):
        self.assertEqual(self.g.control("r1"), {"room_id": "r1", "broker_now": 1000.0, "grant": None, "pending": []})
        ask = self.ask("r1")
        self.ask("r2")
        control = self.g.control("r1")
        self.assertEqual(control["pending"], [{"request_id": ask["request_id"], "destination": "acme-org/repo", "commit_oid": OID,
                                               "expires_utc": 1000.0 + grants.ASK_S}])
        self.clock[0] += 100
        self.utc[0] += 100
        self.assertEqual(self.g.control("r1")["pending"][0]["expires_utc"], 1000.0 + grants.ASK_S)     # the ask's own expiry, not now + 30 min
        self.g.prompt_sent(ask["request_id"], 7)
        grant = self.g.consume(ask["request_id"], "approve", 7)
        control = self.g.control("r1")
        self.assertEqual(control["pending"], [])
        self.assertEqual(control["grant"], {"destination": "acme-org/repo", "approved_utc": 1100.0, "expires_utc": 1100.0 + grants.GRANT_S})
        self.assertNotIn(grant["grant_id"], json.dumps(control))
        self.assertEqual(len(self.g.control("r2")["pending"]), 1)                  # the other room's ask never shows in r1's view, nor r1's grant in r2's
        self.assertIsNone(self.g.control("r2")["grant"])

    def test_control_drops_an_expired_grant_and_an_expired_ask_and_decides_nothing(self):
        self.ask("r1")
        self.clock[0] += grants.ASK_S
        self.assertEqual(self.g.control("r1")["pending"], [])
        self.assertEqual(self.g.unsent(), [])
        self.reload()
        grant = self.approve("r1")
        self.assertEqual(grant["grant_id"], self.g.grants["r1"]["grant_id"])
        self.clock[0] += grants.GRANT_S
        self.assertIsNone(self.g.control("r1")["grant"])
        self.assertEqual(self.count("live"), 1)                                      # reading renews, revokes and ends nothing; the sweeper owns that

    def count(self, state):
        return self.db.db.execute("SELECT COUNT(*) FROM grants WHERE state=?", (state,)).fetchone()[0]

    def test_audit_row_records_key_and_scope_hash_not_the_digest_as_authority(self):
        grant = self.approve()
        row = self.db.db.execute("SELECT * FROM grants WHERE grant_id=?", (grant["grant_id"],)).fetchone()
        self.assertEqual(row["key"], "r1:acme-org/repo")
        self.assertEqual(row["scope_hash"], grant["scope"].hash())
        self.assertEqual(row["state"], "live")


class AddTime(Base):
    """P36-62: the owner's Add 24 hours tap on a grant's own prompt, and what the prompt shows afterwards."""

    def setUp(self):
        super().setUp()
        self.fail_edit = False
        self.bot = telegram.Bot(self.g, "fixture-token", 7, api=mock.Mock(side_effect=self.api))

    def api(self, token, method, params):
        if method == "editMessageText" and self.fail_edit:
            raise policy.Refused("approval Telegram API unavailable")

    def calls(self, method):
        return [c.args[2] for c in self.bot.api.call_args_list if c.args[1] == method]

    def granted(self, room="r1"):
        request = self.ask(room)["request_id"]
        self.g.prompt_sent(request, 7)
        self.g.consume(request, "approve", 7)
        return request

    def later(self, seconds):
        self.clock[0] += seconds
        self.utc[0] += seconds

    def expiry(self, room="r1"):
        return self.g.control(room)["grant"]["expires_utc"]

    def refused(self, request, reason, message=7):
        with self.assertRaises(policy.Refused) as caught:
            self.g.extend(request, message)
        self.assertEqual(str(caught.exception), reason)

    def tap(self, request, sender=7):
        return {"id": "cb", "from": {"id": sender}, "data": "extend:" + request,
                "message": {"message_id": 7, "chat": {"id": 7, "type": "private"}}}

    def test_adds_24h_to_the_current_expiry_of_that_grant_only(self):
        request = self.granted()
        self.granted("r2")
        grant_id, before, other = self.g.grants["r1"]["grant_id"], self.expiry(), self.expiry("r2")
        self.later(3600)
        out = self.g.extend(request, 7)
        self.assertEqual(out["expires_utc"], before + grants.GRANT_S)
        self.assertEqual((self.expiry(), self.expiry("r2")), (out["expires_utc"], other))
        row = self.db.db.execute("SELECT expires_utc, state FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
        self.assertEqual((row["expires_utc"], row["state"]), (out["expires_utc"], "live"))
        mirrored = [(r["sink"], json.loads(r["body"])) for r in self.db.outbox() if "grant_extended" in r["body"]]
        self.assertEqual([(sink, b["room_id"], b["previous_expires_utc"], b["expires_utc"]) for sink, b in mirrored],
                         [("room", "r1", before, out["expires_utc"])])
        self.later(grants.GRANT_S)                          # past the original expiry
        self.reg.refresh(force=True)
        self.assertEqual(self.g.admit("r1", "acme-org", "repo", OID)["grant_id"], grant_id)

    def test_never_more_than_48h_is_held_so_a_second_tap_adds_nothing(self):
        request = self.granted()
        self.later(1)
        first = self.g.extend(request, 7)["expires_utc"]
        self.refused(request, grants.ADD_REFUSALS["early"])
        self.assertEqual(self.expiry(), first)
        self.later(grants.GRANT_S - 1)                      # exactly 24 h remain
        self.assertEqual(self.g.extend(request, 7)["expires_utc"], first + grants.GRANT_S)

    def test_an_expired_grant_is_refused_ended_and_never_revived(self):
        request = self.granted()
        self.later(grants.GRANT_S)
        self.refused(request, "grant expired; fresh ask on next push")
        self.refused(request, grants.ADD_REFUSALS["ended"])
        self.assertEqual(self.g.grants, {})
        self.assertEqual([tuple(r) for r in self.db.db.execute("SELECT state, reason FROM grants")], [("ended", "expired")])

    def test_a_revoked_grant_and_a_scope_changed_at_the_tap_are_refused(self):
        request = self.granted()
        self.g.revoke()
        self.refused(request, grants.ADD_REFUSALS["ended"])
        moved = self.granted()
        self.dirs[A] = (9, 99)
        self.refused(moved, "grant revoked: scope changed")
        self.assertEqual(self.g.grants, {})
        self.assertEqual([r["state"] for r in self.db.db.execute("SELECT state FROM grants")], ["revoked", "revoked"])
        self.assertFalse([r for r in self.db.outbox() if "grant_extended" in r["body"]])

    def test_a_scope_change_after_an_extension_still_revokes(self):
        request = self.granted()
        self.g.extend(request, 7)
        self.dirs[A] = (9, 99)
        self.g.sweep()
        self.assertEqual(self.g.grants, {})

    def test_a_bad_registry_refuses_and_keeps_the_grant_unchanged(self):
        request = self.granted()
        before = self.expiry()
        (self.dir / "rooms.json").write_text("{", encoding="utf-8")
        self.reload()
        self.refused(request, grants.INVALID)
        self.assertEqual(self.expiry(), before)
        self.write_registry()
        self.reload()
        self.assertEqual(self.g.extend(request, 7)["expires_utc"], before + grants.GRANT_S)

    def test_only_the_current_grants_own_prompt_selects_it(self):
        old = self.granted()
        self.refused(old, grants.ADD_REFUSALS["message"], message=8)
        self.refused("0" * 32, grants.ADD_REFUSALS["gone"])
        self.g.revoke()
        self.granted()
        before = self.expiry()
        self.refused(old, grants.ADD_REFUSALS["ended"])
        self.assertEqual(self.expiry(), before)
        self.g = self.make()                                # a broker restart: no ask and no grant survives
        self.refused(old, grants.ADD_REFUSALS["gone"])

    def test_the_tap_adds_time_and_redraws_the_prompt_with_the_new_expiry_and_the_button(self):
        request = self.granted()
        before = self.expiry()
        self.assertFalse(self.bot.callback(self.tap(request, sender=8)))
        self.assertEqual(self.expiry(), before)
        self.assertTrue(self.bot.callback(self.tap(request)))
        shown = "Expires: " + telegram._when(before + grants.GRANT_S)
        (edit,), answer = self.calls("editMessageText"), self.calls("answerCallbackQuery")[-1]["text"]
        self.assertIn(shown, edit["text"])
        self.assertEqual(edit["reply_markup"]["inline_keyboard"], [[{"text": "Add 24 hours", "callback_data": "extend:" + request}]])
        self.assertEqual(answer, "Added 24 hours. " + shown)
        self.assertFalse(self.bot.callback(self.tap(request)))
        self.assertEqual(self.calls("answerCallbackQuery")[-1]["text"], grants.ADD_REFUSALS["early"])
        self.assertEqual(len(self.calls("editMessageText")), 1)

    def test_a_committed_extension_is_answered_as_recorded_when_the_prompt_edit_fails(self):
        request = self.granted()
        before = self.expiry()
        self.fail_edit = True
        self.assertTrue(self.bot.callback(self.tap(request)))
        self.assertEqual(self.expiry(), before + grants.GRANT_S)
        self.assertEqual(self.calls("answerCallbackQuery")[-1]["text"], "Added 24 hours. Expires: " + telegram._when(self.expiry()))
        self.assertEqual(self.bot.edit_error, "approval message edit failed; the decision stands")

    def test_a_late_approval_edit_draws_the_current_grant_never_the_older_expiry(self):
        request = self.ask()["request_id"]
        self.g.prompt_sent(request, 7)
        self.g.decide("r1", request, "approve")             # the cockpit's approval: its prompt edit is still queued
        (queued,) = [json.loads(r["body"]) for r in self.db.outbox() if r["sink"] == "prompt"]
        extended = self.g.extend(request, 7)["expires_utc"]
        self.assertEqual(self.bot.settle(queued), "7")
        edit = self.calls("editMessageText")[-1]
        self.assertIn("Expires: " + telegram._when(extended), edit["text"])
        self.assertEqual(len(edit["reply_markup"]["inline_keyboard"]), 1)
        self.g.revoke()
        self.bot.settle(queued)
        edit = self.calls("editMessageText")[-1]
        self.assertIn("This grant is no longer live.", edit["text"])
        self.assertEqual(edit["reply_markup"]["inline_keyboard"], [])

    # -- P36-63: the room card's +4h and +24h -----------------------------------------------------------------

    def room_refused(self, reason, hours, shown, room="r1"):
        with self.assertRaises(policy.Refused) as caught:
            self.g.extend_room(room, hours, shown)
        self.assertEqual(str(caught.exception), grants.ROOM_ADD_REFUSALS.get(reason, reason))

    def extensions(self):
        return [json.loads(r["body"]) for r in self.db.outbox() if r["sink"] == "room" and "grant_extended" in r["body"]]

    def test_the_room_card_adds_once_per_shown_expiry_to_that_rooms_grant_only(self):
        self.granted()
        self.granted("r2")
        before, other = self.expiry(), self.expiry("r2")
        first = self.g.extend_room("r1", 4, before)["expires_utc"]
        self.assertEqual(first, before + 4 * 3600)
        self.room_refused("changed", 4, before)             # the same tap again, or a second window
        self.assertEqual((self.expiry(), self.expiry("r2")), (first, other))
        (row,) = self.extensions()
        self.assertEqual((row["reason"], row["previous_expires_utc"], row["expires_utc"]), ("the owner added 4 hours", before, first))

    def test_the_room_card_never_leaves_more_than_48h_held(self):
        self.granted()
        self.g.extend_room("r1", 24, self.expiry())         # a fresh grant: exactly 48 h held
        left = lambda: self.g.grants["r1"]["until"] - self.clock[0]
        for hours in (4, 24):
            with self.subTest(hours=hours):
                self.later(left() - (48 - hours) * 3600 - 1)        # one second more than fits
                self.room_refused("over", hours, self.expiry())
                self.later(1)
                self.g.extend_room("r1", hours, self.expiry())
                self.assertEqual(left(), 48 * 3600)

    def test_the_room_card_adds_nothing_without_a_live_valid_grant(self):
        self.room_refused("none", 4, 0.0)
        self.granted()
        shown = self.expiry()
        for hours in (0, 5, 48, 4.0, "4", True, None):
            with self.subTest(hours=hours):
                self.room_refused("hours", hours, shown)
        (self.dir / "rooms.json").write_text("{", encoding="utf-8")
        self.reload()
        self.room_refused(grants.INVALID, 4, shown)
        self.assertEqual(self.expiry(), shown)
        self.write_registry()
        self.reload()
        self.dirs[A] = (9, 99)
        self.room_refused("grant revoked: scope changed", 4, shown)
        self.dirs[A] = (1, 11)
        self.granted()
        shown = self.expiry()
        self.later(grants.GRANT_S)
        self.room_refused("grant expired; fresh ask on next push", 4, shown)
        self.assertEqual((self.g.grants, self.extensions()), ({}, []))

    def test_a_room_extension_redraws_the_grants_own_prompt_and_a_phone_tap_queues_no_redraw(self):
        request = self.granted()
        redraws = lambda: [r for r in self.db.outbox() if r["sink"] == "prompt" and r["id"] != request + ":prompt"]
        self.g.extend(request, 7)
        self.assertEqual(redraws(), [])
        self.later(grants.GRANT_S)
        added = self.g.extend_room("r1", 4, self.expiry())["expires_utc"]
        (row,) = redraws()
        body = json.loads(row["body"])
        self.assertEqual(body, {"status": "approved", "attempt_id": request, "room_id": "r1", "destination": "acme-org/repo",
                                "commit_oid": OID, "message_id": 7})
        self.assertIn(row["attempt"], [e["attempt_id"] for e in self.extensions()])
        self.assertEqual((row["id"], self.bot.settle(body)), (row["attempt"] + ":prompt", "7"))
        edit = self.calls("editMessageText")[-1]
        self.assertIn("Expires: " + telegram._when(added), edit["text"])
        self.assertEqual(edit["reply_markup"]["inline_keyboard"], [[{"text": "Add 24 hours", "callback_data": "extend:" + request}]])

    def test_a_redraw_row_that_cannot_be_written_rolls_the_whole_room_extension_back(self):
        self.granted()
        before, event = self.expiry(), "a" * 32
        with self.db.db:
            self.db.db.execute("INSERT INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)", (event + ":prompt", event, "prompt", "{}"))
        with mock.patch.object(grants.secrets, "token_hex", return_value=event), self.assertRaises(sqlite3.IntegrityError):
            self.g.extend_room("r1", 4, before)
        stored = self.db.db.execute("SELECT expires_utc FROM grants").fetchone()["expires_utc"]
        self.assertEqual((self.expiry(), stored), (before, before))
        self.assertFalse([r for r in self.db.outbox() if "grant_extended" in r["body"]])


class ReadAccount(Base):
    def test_a_bound_room_reads_main_and_an_enrolled_branch_as_the_owners_account(self):
        self.approve()
        self.refs["r1"] = ("refs/heads/osprey",)
        self.assertEqual(self.g.read_account("r1", "acme-org", "repo", policy.MAIN), "acct1")
        self.assertEqual(self.g.read_account("r1", "acme-org", "repo", "refs/heads/osprey"), "acct1")

    def test_an_unbound_room_is_refused_by_name(self):
        with self.assertRaisesRegex(policy.Refused, "^room is not bound to a repo yet"):
            self.g.read_account("r1", "acme-org", "repo", policy.MAIN)

    def test_another_repo_than_the_bound_one_is_refused_by_name(self):
        self.approve()
        with self.assertRaisesRegex(policy.Refused, "^room is bound to acme-org/repo$"):
            self.g.read_account("r1", "acme-org", "other", policy.MAIN)

    def test_a_bound_room_missing_from_the_registry_is_refused_by_name(self):
        self.approve()
        self.write_registry({"r2": B})
        self.reload()
        with self.assertRaisesRegex(policy.Refused, "^room not in registry$"):
            self.g.read_account("r1", "acme-org", "repo", policy.MAIN)

    def test_an_unenrolled_branch_is_refused_by_name(self):
        self.approve()
        with self.assertRaisesRegex(policy.Refused, "^branch not enrolled for this room$"):
            self.g.read_account("r1", "acme-org", "repo", "refs/heads/osprey")


if __name__ == "__main__":
    unittest.main()
