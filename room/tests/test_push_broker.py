"""Broker boundaries with isolated clocks, files and transports; no external calls."""
import http.client
import io
import json
import pathlib
import sqlite3
import tempfile
import traceback
import types
import unittest
import urllib.error
from unittest.mock import Mock, patch

from pushbroker import policy, store, telegram


OID = "a" * 40


class Policy(unittest.TestCase):
    def test_schema_refusal_never_echoes_unknown_keys_or_values(self):
        valid = {"owner": "Acme-Org", "repo": "Repo1", "commit_oid": OID}
        self.assertEqual(policy.request(valid), ("acme-org", "repo1", OID))
        for label, key in (("ordinary", "force"), ("long", "caller_" + "x" * 5000),
                           ("control", "caller\n\r\t\x00text"), ("credential", "credential_text_do_not_echo")):
            with self.subTest(case=label):
                with self.assertRaises(policy.Refused) as caught:
                    policy.request(dict(valid, **{key: "caller_value_do_not_echo"}))
                self.assertEqual(str(caught.exception), "request fields missing or unknown")
                self.assertNotIn(key, str(caught.exception))
                self.assertNotIn("caller_value_do_not_echo", str(caught.exception))
        with self.assertRaisesRegex(policy.Refused, "^request fields missing or unknown$"):
            policy.request({"owner": "o", "repo": "r"})
        with self.assertRaisesRegex(policy.Refused, "^request fields missing or unknown$"):
            policy.request({"repo_id": "repo1", "commit_oid": OID})  # the old shape is refused by name
        with self.assertRaisesRegex(policy.Refused, "^request must be an object$"):
            policy.request([])

    def test_only_a_claimed_destination_and_immutable_commit_are_accepted(self):
        self.assertEqual(policy.request({"owner": "o", "repo": "r", "commit_oid": OID}), ("o", "r", OID))
        for body in ({"owner": "o", "repo": "r", "commit_oid": "HEAD"},
                     {"owner": "o", "repo": "../x", "commit_oid": OID},
                     {"owner": "o/p", "repo": "r", "commit_oid": OID},
                     {"owner": "..", "repo": "r", "commit_oid": OID},
                     {"owner": "o", "repo": "r", "commit_oid": "0" * 40},
                     {"owner": "o", "repo": "r", "commit_oid": OID, "force": True}):
            with self.subTest(body=body), self.assertRaises(policy.Refused):
                policy.request(body)

    def test_destination_builds_a_fixed_remote_and_bundle_path(self):
        dest = policy.Destination("room1", "o", "r", "acct", pathlib.Path("C:/w"), (1, 2))
        self.assertEqual(dest.remote, "git@github.com:o/r.git")
        self.assertEqual(dest.bundle(OID), pathlib.Path("C:/w") / "_scratch" / "push-bundles" / "r" / (OID + ".bundle"))


class Attempts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "audit.db"
        self.db = store.Store(self.path, now=lambda: 100.0, utc=lambda: 1000)
        self.addCleanup(self.db.close)

    def test_result_and_two_outbox_rows_are_atomic_and_replayed_by_id(self):
        attempt = self.db.begin("room1", {"owner": "O", "repo": "R", "commit_oid": OID}, {})
        result = self.db.finish(attempt, "refused", "expired")
        self.assertEqual(result["attempt_id"], attempt)
        self.assertEqual(result["destination"], "o/r")
        rows = self.db.outbox()
        self.assertEqual({r["sink"] for r in rows}, {"room", "phone"})
        self.db.ack(rows[0]["id"], "receipt1")
        self.assertEqual(len(self.db.outbox()), 1)

    def test_a_success_gets_no_phone_row_and_every_other_status_keeps_it(self):
        for status, sinks in (("accepted", {"room"}), ("up-to-date", {"room"}), ("refused", {"room", "phone"}),
                              ("rejected", {"room", "phone"}), ("unknown", {"room", "phone"}), ("failed", {"room", "phone"})):
            with self.subTest(status=status):
                attempt = self.db.begin("room1", {"owner": "O", "repo": "R", "commit_oid": OID}, {})
                self.assertEqual(self.db.finish(attempt, status, "x")["status"], status)
                rows = [r for r in self.db.outbox() if r["attempt"] == attempt]
                self.assertEqual({r["sink"] for r in rows}, sinks)
                self.assertEqual(len(rows), len(sinks))

    def test_unbounded_inputs_never_reach_audit(self):
        attempt = self.db.begin("room1", {"owner": "x/y", "repo": "r", "commit_oid": "HEAD"},
                                {"chair": "c", "session": "s" * 500, "epoch": "e"})
        row = self.db.db.execute("SELECT * FROM attempts WHERE id=?", (attempt,)).fetchone()
        self.assertIsNone(row["repo"])
        self.assertIsNone(row["oid"])
        self.assertEqual(json.loads(row["actor"]), {"chair": "c"})

    def test_a_read_row_records_the_ref_actually_read_main_when_the_request_omits_it(self):
        self.db.read("room1", {"owner": "O", "repo": "R"}, {"chair": "c"}, "head", oid=OID)
        self.db.read("room1", {"owner": "O", "repo": "R", "ref": "refs/heads/osprey"}, {}, "absent")
        self.db.read("room1", {"owner": "O", "repo": "R", "ref": "bad ref"}, {}, "refused", reason="x")
        rows = self.db.db.execute("SELECT * FROM reads ORDER BY id").fetchall()
        self.assertEqual([r["ref"] for r in rows], [policy.MAIN, "refs/heads/osprey", None])
        self.assertEqual((rows[0]["repo"], rows[0]["oid"]), ("o/r", OID))

    def test_pin_records_the_exact_destination_and_directory_identity(self):
        attempt = self.db.begin("room1", {"owner": "o", "repo": "r", "commit_oid": OID}, {})
        scope = types.SimpleNamespace(owner="o", account="acct", workspace="C:\\w", directory_id=(1, 2))
        self.db.pin(attempt, "g" * 32, scope, "d" * 64)
        row = self.db.db.execute("SELECT * FROM attempts WHERE id=?", (attempt,)).fetchone()
        self.assertEqual((row["grant_id"], row["owner"], row["account"], row["workspace"], row["registry_digest"]),
                         ("g" * 32, "o", "acct", "C:\\w", "d" * 64))
        self.assertEqual(json.loads(row["directory_id"]), [1, 2])

    def test_finish_reports_the_grant_state_it_was_given(self):
        for state, revoked, expired in (("active", False, False), ("expired", False, True),
                                        ("revoked", True, False), ("not-admitted", True, False)):
            with self.subTest(state=state):
                attempt = self.db.begin("room1", {"owner": "o", "repo": "r", "commit_oid": OID}, {})
                result = self.db.finish(attempt, "refused", "x", completion_state=state)
                self.assertEqual((result["completion_session_state"], result["completion_revoked"],
                                  result["completion_expired"]), (state, revoked, expired))

    def test_an_audit_db_from_the_session_model_gains_the_pin_columns_in_place(self):
        old = pathlib.Path(self.tmp.name) / "old.db"
        raw = sqlite3.connect(old)
        raw.execute("CREATE TABLE attempts (id TEXT PRIMARY KEY, room TEXT, repo TEXT, oid TEXT, actor TEXT,"
                    " admitted REAL, dispatched REAL, completed REAL, result TEXT)")
        raw.execute("INSERT INTO attempts(id,room) VALUES('old','room1')")
        raw.commit()
        raw.close()
        migrated = store.Store(old)
        self.addCleanup(migrated.close)
        columns = {r["name"] for r in migrated.db.execute("PRAGMA table_info(attempts)")}
        self.assertTrue(set(store.PINS) <= columns)
        self.assertEqual(len(migrated.unfinished()), 1)


class TelegramAPI(unittest.TestCase):
    TOKEN = "123456:credential_sentinel_do_not_echo"
    ERROR = "https://api.telegram.org/bot" + TOKEN + "/sendMessage"

    def response(self, value):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = json.dumps(value).encode()
        return response

    def assert_refused(self, operation):
        try:
            operation()
        except policy.Refused as error:
            self.assertEqual(str(error), "approval Telegram API unavailable")
            self.assertTrue(error.__suppress_context__)
            rendered = "".join(traceback.format_exception(error))
            self.assertNotIn(self.TOKEN, rendered)
            self.assertNotIn(self.ERROR, rendered)
        else:
            self.fail("API failure did not refuse")

    def test_http_failures_at_open_and_read_are_fixed_refusals(self):
        errors = (http.client.HTTPException(self.ERROR),
                  http.client.IncompleteRead(self.ERROR.encode()),
                  http.client.BadStatusLine(self.ERROR),
                  http.client.LineTooLong(self.ERROR))
        for error in errors:
            for stage in ("open", "read"):
                with self.subTest(error=type(error).__name__, stage=stage):
                    response = self.response({"ok": True, "result": {}})
                    with patch.object(telegram.urllib.request, "urlopen") as opened:
                        if stage == "open":
                            opened.side_effect = error
                        else:
                            opened.return_value = response
                            response.read.side_effect = error
                        self.assert_refused(lambda: telegram.api(self.TOKEN, "sendMessage", {}))
                        opened.assert_called_once()
                        self.assertEqual(opened.call_args.kwargs, {"timeout": 35})
                        if stage == "read":
                            response.__exit__.assert_called_once()

    def test_nonobject_and_object_failure_envelopes_refuse(self):
        for value in ([], None, 1, True, self.ERROR, {"ok": False, "description": self.ERROR}, {"ok": True}):
            with self.subTest(value=value):
                response = self.response(value)
                with patch.object(telegram.urllib.request, "urlopen", return_value=response) as opened:
                    self.assert_refused(lambda: telegram.api(self.TOKEN, "sendMessage", {}))
                    opened.assert_called_once()
                    response.__exit__.assert_called_once()

    def test_existing_json_oserror_and_success_controls(self):
        response = self.response(None)
        response.read.return_value = self.ERROR.encode()
        with patch.object(telegram.urllib.request, "urlopen", return_value=response) as opened:
            self.assert_refused(lambda: telegram.api(self.TOKEN, "sendMessage", {}))
            opened.assert_called_once()
            response.__exit__.assert_called_once()
        with patch.object(telegram.urllib.request, "urlopen", side_effect=OSError(self.ERROR)) as opened:
            self.assert_refused(lambda: telegram.api(self.TOKEN, "sendMessage", {}))
            opened.assert_called_once()
        for result in ({"message_id": 33}, [], None):
            with self.subTest(result=result):
                response = self.response({"ok": True, "result": result})
                with patch.object(telegram.urllib.request, "urlopen", return_value=response) as opened:
                    self.assertEqual(telegram.api(self.TOKEN, "sendMessage", {}), result)
                    opened.assert_called_once()
                    response.__exit__.assert_called_once_with(None, None, None)

    UNCHANGED = {"ok": False, "error_code": 400,
                 "description": "Bad Request: message is not modified: specified new message content and reply markup are exactly "
                                "the same as a current content and reply markup of the message"}

    def http_error(self, code, value):
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        return urllib.error.HTTPError(self.ERROR, code, self.ERROR, {}, io.BytesIO(body))

    def test_an_edit_telegram_says_changes_nothing_is_delivered(self):
        bot = telegram.Bot(Mock(), self.TOKEN, 7)
        bot.edit_error = "earlier failure"
        with patch.object(telegram.urllib.request, "urlopen", side_effect=self.http_error(400, self.UNCHANGED)):
            self.assertIs(bot._edit(33, "APPROVED", []), True)
        self.assertIsNone(bot.edit_error)

    def test_every_other_http_error_stays_a_fixed_refusal(self):
        unchanged, text = self.UNCHANGED, self.UNCHANGED["description"]
        cases = [(method, 400, unchanged) for method in ("sendMessage", "editMessageReplyMarkup", "answerCallbackQuery", "getUpdates")]
        cases += [("editMessageText", code, unchanged) for code in (403, 429, 500)]
        cases += [("editMessageText", 400, value) for value in (
            {**unchanged, "ok": True}, {key: v for key, v in unchanged.items() if key != "ok"},
            {**unchanged, "error_code": 401}, {key: v for key, v in unchanged.items() if key != "error_code"},
            {**unchanged, "description": "Bad Request: message is not modified"}, {**unchanged, "description": text + " "},
            {**unchanged, "description": "Bad Request: message to edit not found"}, [unchanged], text.encode(), b"")]
        for method, code, value in cases:
            with self.subTest(method=method, code=code, value=value):
                with patch.object(telegram.urllib.request, "urlopen", side_effect=self.http_error(code, value)):
                    self.assert_refused(lambda: telegram.api(self.TOKEN, method, {}))
        error = self.http_error(400, unchanged)
        error.read = Mock(side_effect=http.client.IncompleteRead(self.ERROR.encode()))
        with patch.object(telegram.urllib.request, "urlopen", side_effect=error):
            self.assert_refused(lambda: telegram.api(self.TOKEN, "editMessageText", {}))
        # Only an actual HTTP 400: the same object in a 200 body is still a failure.
        with patch.object(telegram.urllib.request, "urlopen", return_value=self.response(unchanged)):
            self.assert_refused(lambda: telegram.api(self.TOKEN, "editMessageText", {}))

    ASK = {"request_id": "b" * 32, "first_oid": OID, "message_id": None,
           "scope": types.SimpleNamespace(room_id="room1", destination="o/r", workspace="C:\\w", refs=())}

    def test_prompt_failure_cannot_record_receipt_or_open_a_grant(self):
        for value in ([], {"ok": False}, "http failure"):
            with self.subTest(value=value):
                db = Mock()
                bot = telegram.Bot(db, self.TOKEN, 7)
                response = self.response(value)
                if value == "http failure":
                    response.read.side_effect = http.client.BadStatusLine(self.ERROR)
                with patch.object(telegram.urllib.request, "urlopen", return_value=response) as opened:
                    self.assert_refused(lambda: bot.prompt(self.ASK))
                    opened.assert_called_once()
                    self.assertEqual(db.mock_calls, [])
                    self.assertEqual(bot.offset, 0)

    def test_prompt_success_sends_the_exact_text_and_records_the_receipt_once(self):
        db = Mock()
        bot = telegram.Bot(db, self.TOKEN, 7)
        sent = []
        def api(token, method, params):
            sent.append((method, params))
            return {"message_id": 33}
        bot.api = api
        bot.prompt(self.ASK)
        text = ("Push access request\nRoom: room1\nRepo: o/r (fast-forward only)\nBranches: main\nWorkspace: C:\\w\n"
                "First commit: " + OID[:12] + "\nApprove 24 hours for this repo? Tap within 30 minutes. No automatic renewal.")
        self.assertEqual(sent[0][0], "sendMessage")
        self.assertEqual(sent[0][1]["text"], text)
        buttons = sent[0][1]["reply_markup"]["inline_keyboard"][0]
        self.assertEqual([(b["text"], b["callback_data"]) for b in buttons],
                         [("Approve 24 hours", "approve:" + "b" * 32), ("Deny", "deny:" + "b" * 32)])
        db.prompt_sent.assert_called_once_with("b" * 32, 33)
        self.assertEqual(len(db.mock_calls), 1)

    def test_the_prompt_and_the_phone_receipt_name_the_frozen_branches(self):
        sent = []
        bot = telegram.Bot(Mock(), self.TOKEN, 7, api=lambda token, method, params: sent.append(params) or {"message_id": 33})
        scope = types.SimpleNamespace(**{**vars(self.ASK["scope"]), "refs": ("refs/heads/backup", "refs/heads/osprey")})
        bot.prompt(dict(self.ASK, scope=scope))
        self.assertIn("\nBranches: main, backup, osprey\n", sent[0]["text"])
        body = lambda ref: json.dumps({"room_id": "r1", "status": "accepted", "destination": "o/r", "commit_oid": OID, "ref": ref})
        self.assertEqual(telegram.summary(body("refs/heads/osprey")), f"Push accepted: o/r [osprey] {OID[:12]} (room r1)")
        self.assertEqual(telegram.summary(body("refs/heads/main")), f"Push accepted: o/r {OID[:12]} (room r1)")      # main keeps its old line

    def test_an_ask_already_shown_is_not_sent_again(self):
        bot = telegram.Bot(Mock(), self.TOKEN, 7, api=Mock())
        bot.prompt(dict(self.ASK, message_id=5))
        bot.api.assert_not_called()


class Callbacks(unittest.TestCase):
    PENDING = dict(scope=types.SimpleNamespace(room_id="r1", destination="acme-org/repo"), first_oid="a" * 40)

    def bot(self, api=None, db=None):
        db = db or Mock()
        db.lookup_pending.return_value = self.PENDING
        db.grant_expiry.return_value = 1000.0
        return telegram.Bot(db, "not-a-live-token", 7, api=api or Mock())

    def tap(self, action="approve"):
        return {"id": "telegram-id", "from": {"id": 7}, "message": {"message_id": 33, "chat": {"id": 7, "type": "private"}},
                "data": action + ":" + "b" * 32}

    def test_an_accepted_tap_replaces_the_prompt_with_the_verdict_and_its_buttons(self):
        add = [[{"text": "Add 24 hours", "callback_data": "extend:" + "b" * 32}]]
        for action, word, keyboard in (("approve", "APPROVED", add), ("deny", "DENIED", [])):
            api = Mock()
            self.assertTrue(self.bot(api).callback(self.tap(action)))
            edit, answer = (call.args for call in api.call_args_list)
            self.assertEqual(edit[1], "editMessageText")
            self.assertEqual(edit[2]["message_id"], 33)
            self.assertEqual(edit[2]["reply_markup"], {"inline_keyboard": keyboard})
            self.assertTrue(edit[2]["text"].startswith(word))
            self.assertNotIn("no new ask", edit[2]["text"])
            for part in ("Room: r1", "Repo: acme-org/repo", "First commit: " + "a" * 12):
                self.assertIn(part, edit[2]["text"])
            self.assertEqual((answer[1], answer[2]["text"]), ("answerCallbackQuery", "Recorded"))

    def test_a_refused_or_replayed_tap_never_rewrites_the_prompt(self):
        db, api = Mock(), Mock()
        db.consume.side_effect = policy.Refused("approval expired or mismatched")
        self.assertFalse(self.bot(api, db).callback(self.tap()))
        self.assertEqual([call.args[1] for call in api.call_args_list], ["answerCallbackQuery"])
        db.lookup_pending.side_effect = policy.Refused("approval absent or consumed")      # a replay after an accepted decision
        api.reset_mock()
        self.assertFalse(self.bot(api, db).callback(self.tap()))
        self.assertEqual([call.args[1] for call in api.call_args_list], ["answerCallbackQuery"])

    def test_a_failed_edit_leaves_the_decision_standing_and_shows_until_the_next_edit_works(self):
        def api(token, method, params):
            if method == "editMessageText" and fail:
                raise policy.Refused("approval Telegram API unavailable")
        bot = self.bot(Mock(side_effect=api))
        fail = True
        self.assertTrue(bot.callback(self.tap()))
        self.assertEqual(bot.edit_error, "approval message edit failed; the decision stands")
        fail = False
        self.assertTrue(bot.callback(self.tap()))
        self.assertIsNone(bot.edit_error)

    def test_only_exact_private_sender_message_and_broker_request_consumes(self):
        db = Mock()
        db.lookup_pending.return_value = self.PENDING
        db.grant_expiry.return_value = None
        api = Mock()
        bot = telegram.Bot(db, "not-a-live-token", 7, api=api)
        valid = {"id": "telegram-id", "from": {"id": 7}, "message": {
            "message_id": 33, "chat": {"id": 7, "type": "private"}}, "data": "approve:" + "b" * 32}
        self.assertTrue(bot.callback(valid))
        db.consume.assert_called_once_with("b" * 32, "approve", 33)
        db.reset_mock()
        for change in ({"from": {"id": 8}}, {"data": "approve:telegram-id"},
                       {"message": {"message_id": 33, "chat": {"id": 7, "type": "group"}}},
                       {"inline_message_id": "inline"}):
            self.assertFalse(bot.callback(dict(valid, **change)))
        db.consume.assert_not_called()

    def test_a_refused_tap_answers_the_spinner_with_a_fixed_text(self):
        db = Mock()
        db.consume.side_effect = policy.Refused("approval expired or mismatched")
        api = Mock()
        bot = telegram.Bot(db, "not-a-live-token", 7, api=api)
        valid = {"id": "telegram-id", "from": {"id": 7}, "message": {
            "message_id": 33, "chat": {"id": 7, "type": "private"}}, "data": "deny:" + "b" * 32}
        self.assertFalse(bot.callback(valid))
        self.assertEqual(api.call_args.args[2]["text"], "Refused: expired or mismatched")

    def test_a_known_refusal_uses_the_durable_reason_without_rewriting_the_prompt(self):
        db, api = Mock(), Mock()
        reason = "Approval expired: the Desk must resubmit for a new ask."
        db.callback_refusal.side_effect = [None, reason]
        db.consume.side_effect = policy.Refused("approval expired or mismatched")
        bot = self.bot(api, db)
        self.assertFalse(bot.callback(self.tap()))
        self.assertEqual([call.args[1] for call in api.call_args_list], ["answerCallbackQuery"])
        self.assertEqual(api.call_args.args[2]["text"], reason)


if __name__ == "__main__":
    unittest.main()
