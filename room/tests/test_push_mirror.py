"""The push broker's phone mirror sends one readable line per outbox row, never the raw result JSON, and never throws on a bad row."""
import json
import unittest

from pushbroker import telegram
from pushbroker.policy import Refused

OID = "0123456789abcdef" * 2 + "01234567"
DASH = "—"


def result(**over):
    out = {"room_id": "tsar", "status": "accepted", "destination": "acme-spec/TSaR", "commit_oid": OID,
           "attempt_id": "a" * 32, "completed": True, "reason": None}
    out.update(over)
    return json.dumps(out, sort_keys=True)


class Summary(unittest.TestCase):
    def test_an_accepted_push_is_status_destination_short_commit_and_room(self):
        self.assertEqual(telegram.summary(result()), f"Push accepted: acme-spec/TSaR {OID[:12]} (room tsar)")

    def test_a_rejected_push_carries_its_reason_after_the_identity(self):
        text = telegram.summary(result(status="rejected", reason="not a fast-forward"))
        self.assertEqual(text, f"Push rejected: acme-spec/TSaR {OID[:12]} (room tsar) {DASH} not a fast-forward")

    def test_a_refused_attempt_with_null_destination_and_commit_is_still_a_line(self):
        text = telegram.summary(result(status="refused", destination=None, commit_oid=None, reason="no grant"))
        self.assertEqual(text, f"Push refused: no destination no commit (room tsar) {DASH} no grant")

    def test_a_missing_or_odd_status_reads_unknown_never_a_success(self):
        for status in (None, "", 7, ["accepted"]):
            with self.subTest(status=status):
                self.assertTrue(telegram.summary(result(status=status)).startswith("Push unknown: "))
        body = json.loads(result())
        del body["status"]
        self.assertTrue(telegram.summary(json.dumps(body)).startswith("Push unknown: "))

    def test_anything_that_is_not_a_result_object_is_the_fixed_unreadable_line(self):
        for body in ("{not json", "null", "[1, 2]", "7", '"text"', "", None, json.dumps({"status": "accepted"}),
                     json.dumps({"room_id": 5, "status": "accepted"})):
            with self.subTest(body=body):
                self.assertEqual(telegram.summary(body), telegram.UNREADABLE)

    def test_a_long_reason_stays_inside_the_bound_with_the_identity_first(self):
        text = telegram.summary(result(status="failed", reason="x" * 9000))
        self.assertEqual(len(text), telegram.LIMIT)
        self.assertTrue(text.startswith(f"Push failed: acme-spec/TSaR {OID[:12]} (room tsar)"))

    def test_no_summary_carries_the_raw_json(self):
        for body in (result(), result(status="refused", destination=None), "{not json"):
            self.assertNotIn("{", telegram.summary(body))
            self.assertNotIn("attempt_id", telegram.summary(body))


class Mirror(unittest.TestCase):
    def bot(self, api):
        return telegram.Bot(None, "token", 42, api=api)

    def test_mirror_sends_the_summary_and_returns_the_message_receipt(self):
        sent = []
        bot = self.bot(lambda token, method, params: sent.append((method, params)) or {"message_id": 9})
        self.assertEqual(bot.mirror({"body": result()}), "9")
        self.assertEqual(sent, [("sendMessage", {"chat_id": 42, "text": f"Push accepted: acme-spec/TSaR {OID[:12]} (room tsar)"})])

    def test_an_unreadable_row_is_still_sent_as_the_fixed_line(self):
        sent = []
        bot = self.bot(lambda token, method, params: sent.append(params["text"]) or {"message_id": 3})
        self.assertEqual(bot.mirror({"body": "null"}), "3")
        self.assertEqual(sent, [telegram.UNREADABLE])

    def test_a_send_without_a_message_receipt_still_refuses_so_the_row_stays_pending(self):
        for reply in ({}, {"message_id": "9"}, None):
            with self.subTest(reply=reply):
                with self.assertRaises(Refused):
                    self.bot(lambda token, method, params, reply=reply: reply).mirror({"body": result()})

    def test_a_failed_send_raises_and_is_not_swallowed(self):
        def down(token, method, params):
            raise Refused("approval Telegram API unavailable")
        with self.assertRaises(Refused):
            self.bot(down).mirror({"body": result()})


if __name__ == "__main__":
    unittest.main()
