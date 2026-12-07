"""P37-17 round 1: Approvals._answer reads the indexed answers to its ask (log.answers_of), not a scan of every hot event,
and keeps every filter it had: the target or jake only, never the asker, administrative and relay-file answers ignored, an
outsider's withdrawal a deny word, `deferred` skipped so a later decisive answer closes the ask."""
import unittest

from room import db
from room.desk import APPROVAL
from room.tests.test_occap import Rig


class AnswerSource(Rig):
    def setUp(self):
        super().setUp()
        self.a = self.approvals()
        self.ask = self.room._ask("cc2", {"to": "@OC", "items": ["D1: allow Bash whoami?"]}, ask_type=APPROVAL)["id"]

    def answer(self, frm, disposition, body="", **meta):
        db.record(self.log, self.store, frm=frm, to=["cc2"], kind="answer", arc=self.room._arc("cc2"), refs=[self.ask],
                  body=body, meta=dict(meta, disposition=disposition))

    def test_no_answer_is_none_and_a_decisive_one_is_returned_at_once(self):
        self.assertIsNone(self.a._answer(self.ask, "@OC", "cc2"))
        self.answer("oc", "approve", "go ahead")
        self.assertEqual(self.a._answer(self.ask, "@OC", "cc2"), ("approve", "go ahead", "oc"))

    def test_it_never_walks_the_store_events(self):
        class NoWalk(dict):
            def values(self):
                raise AssertionError("_answer walked every hot event")
            items = values
            __iter__ = values
        self.answer("oc", "deny", "no")
        self.store.events = NoWalk(self.store.events)
        self.assertEqual(self.a._answer(self.ask, "@OC", "cc2")[::2], ("deny", "oc"))

    def test_administrative_and_relay_file_answers_decide_nothing(self):
        self.answer("oc", "approve", administrative=True)
        self.answer("oc", "approve", source_file="from_oc_to_cc2_1.md")
        self.assertIsNone(self.a._answer(self.ask, "@OC", "cc2"))

    def test_only_the_target_or_the_owner_decides_and_never_the_asker(self):
        self.answer("cc2", "approve")                    # the asker
        self.answer("bystander", "approve")              # neither the target nor jake
        self.assertIsNone(self.a._answer(self.ask, "@OC", "cc2"))
        self.answer("jake", "deny", "no")
        self.assertEqual(self.a._answer(self.ask, "@OC", "cc2")[::2], ("deny", "jake"))

    def test_an_outsiders_withdrawal_ends_the_hold_as_a_deny_word(self):
        self.answer("bystander", "withdrawn")
        self.assertEqual(self.a._answer(self.ask, "@OC", "cc2")[::2], ("withdrawn", "bystander"))

    def test_a_deferred_answer_is_skipped_so_a_later_decisive_one_closes_it(self):
        self.answer("oc", "deferred")
        self.assertIsNone(self.a._answer(self.ask, "@OC", "cc2"))
        self.answer("jake", "approve")
        self.assertEqual(self.a._answer(self.ask, "@OC", "cc2")[::2], ("approve", "jake"))

    def test_an_answer_to_another_ask_is_not_this_asks(self):
        other = self.room._ask("cc2", {"to": "@OC", "items": ["D1: allow Bash id?"]}, ask_type=APPROVAL)["id"]
        db.record(self.log, self.store, frm="oc", to=["cc2"], kind="answer", arc=self.room._arc("cc2"), refs=[other],
                  body="", meta={"disposition": "approve"})
        self.assertIsNone(self.a._answer(self.ask, "@OC", "cc2"))


if __name__ == "__main__":
    unittest.main()
