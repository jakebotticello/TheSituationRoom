"""Native batches (P18-13 Piece B S1, plan r9 §1-2, §7): a claim is recorded before the submit, binds to a turn, and a bound
answer SETTLES it as progress only: the ids become delivery unknown (not read, never made again, listed flagged by the inbox)
until the PostToolUse of that exact inbox response confirms them. Nothing releases an attempt but a recorded owner/OC decision.

    python -m unittest room.tests.test_native_batches
"""
import io
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import batches, bridge, db, hook_posttooluse, mcp
from room.store import Store

ARC = "T_arc"
SEATED = 1.0
G, S = 1, "S1"
NATIVE = "native"


class Native(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = pathlib.Path(self._tmp.name)
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.addCleanup(self.log.close)
        chairs = mcp.Chairs(tmp / "chair_tokens.json")
        chairs.mint("c1")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=chairs)
        self.epoch = batches.fence(self.store, self.log, "c1", ARC, NATIVE)
        batches.enable(self.store, self.log, "c1", ARC, NATIVE, self.epoch)

    def mail(self, body="switch now", kind="order"):
        return db.record(self.log, self.store, frm="oc", to=["c1"], kind=kind, arc=ARC, body=body)

    def claim(self, session=S):
        return batches.claim(self.store, self.log, "c1", ARC, SEATED, G, session, NATIVE, self.epoch)

    def bound(self, claim_id, turn="t1", session=S):
        return batches.bound(self.store, self.log, "c1", ARC, G, session, claim_id, turn, NATIVE, self.epoch)

    def settled(self, claim_id, turn="t1", reason="answer", aborted=False, session=S):
        return batches.settled(self.store, self.log, "c1", ARC, G, session, claim_id, turn, reason, aborted, NATIVE, self.epoch)

    def events(self, name):
        return [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == name]

    def attempt(self, body="switch now"):
        """A claimed, bound attempt: -> (mail event, claim)."""
        order = self.mail(body)
        c = self.claim()
        self.assertTrue(self.bound(c["claim_id"]))
        return order, c

    # ---------------- claim ----------------
    def test_a_claim_ends_with_its_own_line_and_a_second_claim_is_refused(self):
        self.mail()
        c = self.claim()
        self.assertTrue(c["text"].endswith(f"[room claim {c['claim_id']}]"))
        self.assertEqual(c["body_sha256"], self.events("batch")[0]["meta"]["body_sha256"])
        self.assertIsNone(self.claim())                                      # one attempt stands
        self.assertIsNone(batches.make(self.store, self.log, "c1", ARC, SEATED, G, S, "wake", transport=NATIVE, epoch=self.epoch))
        self.assertEqual([u["stage"] for u in batches.unresolved(self.store, "c1")], ["claimed"])

    def test_unresolved_says_whether_an_attempt_is_bound_and_which_mail_it_carries(self):
        order = self.mail()
        c = self.claim()
        [a] = batches.unresolved(self.store, "c1")
        self.assertEqual((a["bound"], a["ids"]), (False, [order["id"]]))
        self.assertTrue(self.bound(c["claim_id"]))
        [a] = batches.unresolved(self.store, "c1")
        self.assertEqual((a["bound"], a["ids"]), (True, [order["id"]]))

    def test_nothing_waiting_is_no_claim(self):
        self.assertIsNone(self.claim())

    def test_the_identical_body_gets_a_fresh_claim_id_after_a_release(self):
        self.mail("same")
        first = self.claim()
        self.assertTrue(batches.release(self.store, self.log, "c1", ARC, first["batch_id"], "oc", "room:1"))
        second = self.claim()
        self.assertNotEqual(second["claim_id"], first["claim_id"])
        self.assertNotEqual(second["batch_id"], first["batch_id"])
        self.assertEqual(second["ids"], first["ids"])

    # ---------------- bound ----------------
    def test_bound_binds_the_first_turn_only_and_only_the_open_claim(self):
        self.mail()
        c = self.claim()
        self.assertFalse(self.bound("room:999999"))                          # not this chair's claim
        self.assertTrue(self.bound(c["claim_id"], "t1"))
        self.assertFalse(self.bound(c["claim_id"], "t2"))
        self.assertFalse(self.bound(c["claim_id"], "t1"))
        self.assertEqual(len(self.events("batch_bound")), 1)

    # ---------------- settled ----------------
    def test_a_bound_answer_settles_as_progress_and_the_ids_are_delivery_unknown(self):
        order, c = self.attempt()
        self.assertEqual(self.settled(c["claim_id"]), "settled")
        self.assertEqual(self.events("delivered"), [])                       # settled marks nothing read
        self.assertEqual(list(bridge.unconfirmed(self.store, "c1")), [order["id"]])
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c1", SEATED, G)], [order["id"]])   # still unread
        self.assertEqual(bridge.unread(self.store, "c1", SEATED, G, waiting=True), [])
        self.assertEqual(batches.unresolved(self.store, "c1"), [])           # dispatch is free again
        self.assertIsNone(self.claim())                                      # but the same ids are never made again
        later = self.mail("next")
        self.assertEqual(self.claim()["ids"], [later["id"]])

    def test_a_late_or_duplicate_settle_never_reopens_or_rebinds(self):
        _, c = self.attempt()
        self.assertEqual(self.settled(c["claim_id"]), "settled")
        self.assertIsNone(self.settled(c["claim_id"]))
        self.assertFalse(self.bound(c["claim_id"], "t9"))
        self.assertEqual(len(self.events("batch_settled")), 1)

    def test_a_settle_for_another_turn_or_an_unbound_claim_is_refused(self):
        self.mail()
        c = self.claim()
        self.assertIsNone(self.settled(c["claim_id"]))                       # never bound
        self.bound(c["claim_id"], "t1")
        self.assertIsNone(self.settled(c["claim_id"], turn="t2"))

    def test_anything_but_a_clean_answer_is_ambiguous_blocks_mail_and_is_never_replayed(self):
        for reason, aborted in (("aborted", True), ("refusal", False), ("error", False), (None, False), ("answer", True),
                                ("answer", None), ("other", False)):
            with self.subTest(reason=reason, aborted=aborted):
                self.setUp()
                _, c = self.attempt()
                self.assertEqual(self.settled(c["claim_id"], reason=reason, aborted=aborted), "ambiguous")
                self.assertEqual([u["stage"] for u in batches.unresolved(self.store, "c1")], ["needs_resolve"])
                self.mail("more")
                self.assertIsNone(self.claim())                              # blocks new mail, nothing replayed
                self.assertEqual(bridge.unconfirmed(self.store, "c1"), {})

    def test_a_later_matching_answer_settles_an_ambiguous_attempt_but_a_later_non_answer_does_not(self):
        _, c = self.attempt()
        self.assertEqual(self.settled(c["claim_id"], reason="error"), "ambiguous")
        self.assertEqual(self.settled(c["claim_id"], reason="aborted", aborted=True), "ambiguous")
        self.assertEqual(len(self.events("batch_receipt")), 1)               # one ambiguous receipt per bound turn
        self.assertEqual(self.settled(c["claim_id"]), "settled")
        self.assertEqual(batches.unresolved(self.store, "c1"), [])

    def test_a_fence_does_not_refuse_a_late_bound_or_answer_but_new_claims_stay_refused(self):
        order = self.mail()
        c = self.claim()
        batches.fence(self.store, self.log, "c1", ARC, NATIVE)               # the order watch fenced the chair
        self.assertFalse(batches.bound(self.store, self.log, "c1", ARC, G, S, c["claim_id"], "t1", NATIVE, self.epoch + 5))
        self.assertTrue(self.bound(c["claim_id"]))                           # a wrong epoch never reports; the claim's own does
        self.assertEqual(self.settled(c["claim_id"]), "settled")
        self.assertEqual(list(bridge.unconfirmed(self.store, "c1")), [order["id"]])
        self.mail("next")
        self.assertIsNone(self.claim())                                      # still fenced: no new claim

    def test_a_silence_receipt_names_the_claim_and_a_wrong_claim_id_is_refused(self):
        self.mail()
        c = self.claim()
        args = (self.store, self.log, "c1", ARC, G, S, c["batch_id"], "ambiguous", "silence", "watch")
        kw = dict(transport=NATIVE, epoch=self.epoch, body_sha256=c["body_sha256"])
        self.assertFalse(batches.receipt(*args, claim_id=None, **kw))
        self.assertFalse(batches.receipt(*args, claim_id="room:999999", **kw))
        self.assertTrue(batches.receipt(*args, claim_id=c["claim_id"], **kw))
        self.assertEqual([u["stage"] for u in batches.unresolved(self.store, "c1")], ["needs_resolve"])

    # ---------------- release, restart, successor ----------------
    def test_release_needs_a_recorded_the_owner_or_oc_decision(self):
        self.mail()
        c = self.claim()
        for who, ref in (("c1", "room:1"), ("oc", ""), ("oc", None)):
            self.assertFalse(batches.release(self.store, self.log, "c1", ARC, c["batch_id"], who, ref))
        self.assertFalse(batches.release(self.store, self.log, "other", ARC, c["batch_id"], "oc", "room:1"))
        self.assertEqual(len(batches.unresolved(self.store, "c1")), 1)
        self.assertTrue(batches.release(self.store, self.log, "c1", ARC, c["batch_id"], "jake", "room:1"))
        self.assertEqual(batches.unresolved(self.store, "c1"), [])
        self.assertFalse(batches.release(self.store, self.log, "c1", ARC, c["batch_id"], "jake", "room:1"))

    def test_a_successor_session_inherits_the_standing_attempt_and_the_delivery_unknown_ids(self):
        order, c = self.attempt()
        self.assertEqual(batches.make(self.store, self.log, "c1", ARC, SEATED, G, "S2", "wake", transport=NATIVE,
                                      epoch=self.epoch), None)              # the stuck attempt blocks the new session
        self.assertEqual(len(batches.unresolved(self.store, "c1")), 1)
        self.assertEqual(self.settled(c["claim_id"], session="S2"), None)     # and only its own session settles it
        self.assertEqual(self.settled(c["claim_id"]), "settled")
        reborn = Store()                                                     # a restart: the log replays
        db.replay(self.log, reborn)
        self.assertEqual(list(bridge.unconfirmed(reborn, "c1")), [order["id"]])
        self.assertEqual(bridge.unread(reborn, "c1", SEATED, G, waiting=True), [])

    def test_a_standing_attempt_survives_a_restart(self):
        self.mail()
        self.claim()
        reborn = Store()
        db.replay(self.log, reborn)
        self.assertEqual([u["stage"] for u in batches.unresolved(reborn, "c1")], ["claimed"])

    # ---------------- the inbox and its confirmation ----------------
    def test_the_inbox_lists_delivery_unknown_flagged_and_marks_nothing_read_itself(self):
        order, c = self.attempt()
        self.settled(c["claim_id"])
        fresh = self.mail("brand new", kind="say")
        out = self.room._inbox("c1", {})
        by_id = {e["id"]: e for e in out["events"]}
        self.assertIn("delivery unconfirmed", by_id[order["id"]]["delivery_unconfirmed"])
        self.assertNotIn("delivery_unconfirmed", by_id[fresh["id"]])
        self.assertEqual(out["delivered"], [fresh["id"]])                    # only the ordinary mail is read now
        self.assertEqual(list(bridge.unconfirmed(self.store, "c1")), [order["id"]])
        self.assertEqual(next(iter(out)), "response_id")                      # first key: a quoted body cannot come first
        self.assertEqual(self.events("inbox_response")[0]["meta"]["ids"], [order["id"]])

    def test_an_inbox_with_no_unknown_ids_carries_no_response_id(self):
        self.mail()
        self.assertNotIn("response_id", self.room._inbox("c1", {}))
        self.assertEqual(self.events("inbox_response"), [])

    def test_the_posttool_for_that_response_confirms_once_and_an_unseen_response_confirms_nothing(self):
        order, c = self.attempt()
        self.settled(c["claim_id"])
        rid = self.room._inbox("c1", {})["response_id"]
        self.assertEqual(list(bridge.unconfirmed(self.store, "c1")), [order["id"]])          # the answer alone proves nothing
        self.room.posttool("c1", generation=G, session=S, response_id="room:999999")
        self.assertEqual(list(bridge.unconfirmed(self.store, "c1")), [order["id"]])
        self.room.posttool("c1", generation=G, session=S, response_id=rid)
        self.room.posttool("c1", generation=G, session=S, response_id=rid)                   # a duplicate
        self.assertEqual(bridge.unconfirmed(self.store, "c1"), {})
        self.assertEqual([(e["meta"]["via"], e["refs"]) for e in self.events("delivered")], [("inbox", [order["id"]])])
        self.assertEqual(bridge.unread(self.store, "c1", SEATED, G), [])

    def test_a_subagents_posttool_confirms_no_inbox_read_but_the_main_thread_and_an_absent_agent_still_do(self):
        order, c = self.attempt()
        self.settled(c["claim_id"])
        rid = self.room._inbox("c1", {})["response_id"]
        for agent in ("sub-1", "  sub-2 "):
            self.assertEqual(self.room.posttool("c1", generation=G, session=S, response_id=rid, agent_id=agent), {"nudge": None})
        self.assertEqual(list(bridge.unconfirmed(self.store, "c1")), [order["id"]])           # P37-2 #1: a subagent saw nothing for the chair
        self.room.posttool("c1", generation=G, session=S, response_id=rid, agent_id="main")
        self.assertEqual(bridge.unconfirmed(self.store, "c1"), {})                             # 'main' is today's behavior

    def test_another_chairs_response_id_confirms_nothing(self):
        order, c = self.attempt()
        self.settled(c["claim_id"])
        rid = self.room._inbox("c1", {})["response_id"]
        self.assertEqual(bridge.confirm_inbox(self.store, self.log, "someone", ARC, rid), [])
        self.assertEqual(list(bridge.unconfirmed(self.store, "c1")), [order["id"]])

    def test_unconfirmed_projection_invalidates_and_keeps_chairs_and_callers_isolated(self):
        self.assertEqual(bridge.unconfirmed(self.store, "c1"), {})
        for chair, sent_at in (("c1", "first"), ("c2", "other")):
            db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=ARC,
                      meta={"event": "batch_settled", "chair": chair, "ids": ["m1"], "sent_at": sent_at})
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC,
                  meta={"event": "batch_settled", "chair": "c1", "ids": ["m1"], "sent_at": "later"})
        first = bridge.unconfirmed(self.store, "c1")
        self.assertEqual(first, {"m1": "first"})
        first["m1"] = "caller changed"
        self.assertEqual(bridge.unconfirmed(self.store, "c1"), {"m1": "first"})
        self.assertEqual(bridge.unconfirmed(self.store, "c2"), {"m1": "other"})
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, refs=["m1"],
                  meta={"event": "delivered", "chair": "c1", "via": "nudge"})
        self.assertEqual(bridge.unconfirmed(self.store, "c1"), {"m1": "first"})
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, refs=["m1"],
                  meta={"event": "delivered", "chair": "c1", "via": "inbox"})
        self.assertEqual(bridge.unconfirmed(self.store, "c1"), {})
        self.assertEqual(bridge.unconfirmed(self.store, "c2"), {"m1": "other"})

    def test_new_mail_and_acks_reach_the_projection_without_a_bucket_walk(self):
        """oc#175: unconfirmed folds the log's settles and reads once, then only what is appended. Every state in between
        is what a fresh store replayed from the same log answers."""
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC,
                  meta={"event": "batch_settled", "chair": "c1", "ids": ["m1"], "sent_at": "first"})
        with mock.patch.object(self.store, "bucket", wraps=self.store.bucket) as bucket:
            self.assertEqual(bridge.unconfirmed(self.store, "c1"), {"m1": "first"})
            self.mail("a new message")
            self.assertEqual(bridge.unconfirmed(self.store, "c1"), {"m1": "first"})
            db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, refs=["unrelated"],
                      meta={"event": "delivered", "chair": "c1", "via": "inbox"})
            self.assertEqual(bridge.unconfirmed(self.store, "c1"), {"m1": "first"})
            db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, refs=["m1"],
                      meta={"event": "delivered", "chair": "c1", "via": "inbox"})
            self.assertEqual(bridge.unconfirmed(self.store, "c1"), {})
            self.assertEqual(bucket.call_args_list, [])
        fresh = Store()
        for e in self.log.since(0):
            fresh.upsert_event(e)
        self.assertEqual(bridge.unconfirmed(fresh, "c1"), {})


class HookResponseId(unittest.TestCase):
    def event(self, text, tool="mcp__room__inbox"):
        return {"tool_name": tool, "tool_response": [{"type": "text", "text": text}]}

    def test_it_reads_the_first_response_id_of_an_inbox_answer(self):
        text = json.dumps({"response_id": "room:41", "events": [{"body": 'quotes "response_id": "room:7"'}]})
        self.assertEqual(hook_posttooluse.response_id(self.event(text)), "room:41")
        self.assertEqual(hook_posttooluse.response_id({"tool_name": "mcp__room__inbox", "tool_response": {"content": [
            {"type": "text", "text": text}]}}), "room:41")

    def test_no_id_or_another_tool_is_none(self):
        self.assertIsNone(hook_posttooluse.response_id(self.event(json.dumps({"events": []}))))
        self.assertIsNone(hook_posttooluse.response_id(self.event(json.dumps({"response_id": "room:41"}), tool="Bash")))
        self.assertIsNone(hook_posttooluse.response_id({}))


class HookSubagent(unittest.TestCase):
    """P37-2 #1: the hook's own half. A subagent's call neither sends nor clears the shared `emitted` marker."""

    def run_hook(self, event, marker="room:5"):
        sent, cleared = [], []
        def call(path, body, timeout):
            sent.append(body)
            return 200, b'{"nudge": null}'
        with mock.patch.object(hook_posttooluse.sys, "stdin", io.StringIO(json.dumps(event))), \
                mock.patch.dict(hook_posttooluse.os.environ, {"ROOM_CHAIR": "c1"}), \
                mock.patch.object(hook_posttooluse.hook_batch, "emitted", return_value=marker), \
                mock.patch.object(hook_posttooluse.hook_batch, "call", call), \
                mock.patch.object(hook_posttooluse.hook_batch, "clear", lambda: cleared.append(True)), \
                mock.patch.object(hook_posttooluse, "load", return_value={}):
            hook_posttooluse.run()
        return sent[0], cleared

    def test_a_subagent_call_sends_its_id_and_no_marker_and_leaves_the_marker(self):
        for agent in ("sub-1", " sub-2 "):
            body, cleared = self.run_hook({"session_id": "S", "tool_name": "Bash", "tool_use_id": "t", "agent_id": agent})
            self.assertEqual((body["agent_id"], "emitted" in body, "response_id" in body, cleared), (agent, False, False, []))

    def test_the_main_thread_and_an_absent_field_send_the_marker_and_clear_it(self):
        for extra in ({}, {"agent_id": "main"}, {"agent_id": ""}, {"agent_id": None}):
            body, cleared = self.run_hook({"session_id": "S", "tool_name": "Bash", "tool_use_id": "t", **extra})
            self.assertEqual((body.get("emitted"), "agent_id" in body, cleared), ("room:5", False, [True]))

    def test_the_harness_run_time_is_sent_only_when_the_event_carries_one(self):
        call = {"session_id": "S", "tool_name": "Bash", "tool_use_id": "t"}
        self.assertEqual(self.run_hook({**call, "duration_ms": 61000})[0]["duration_ms"], 61000)
        for event in (call, {**call, "duration_ms": None}):
            self.assertNotIn("duration_ms", self.run_hook(event)[0])


if __name__ == "__main__":
    unittest.main()
