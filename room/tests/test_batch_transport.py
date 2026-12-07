"""The batch transport contract (oc room:168248, REV room:166407, 168193, 168328): who may deliver a chair's mail, and what
may be believed about it. One transport holds a chair across sessions (fence, then enable); a receipt is evidence only
(accepted or ambiguous marks nothing read and is never re-sent); only an ack reads the ids; a native receipt must carry the
hash of the exact text; one batch id is one rendered text. Claude (hook) and Codex (appserver) run the same rules.

    python -m unittest room.tests.test_batch_transport
"""
import hashlib
import pathlib
import tempfile
import unittest

from room import batches, bridge, db
from room.store import Store

ARC = "T_arc"
SEATED = 1.0
G, S = 1, "S1"
NATIVE = "native"
APPSERVER = "appserver"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Transport(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self.log.close)

    def mail(self, body="switch now", kind="order"):
        return db.record(self.log, self.store, frm="oc", to=["c1"], kind=kind, arc=ARC, body=body)

    def make(self, session=S, via="wake", **kw):
        return batches.make(self.store, self.log, "c1", ARC, SEATED, G, session, via, **kw)

    def ack(self, batch_id, session=S, **kw):
        return batches.ack(self.store, self.log, "c1", ARC, G, session, batch_id, **kw)

    def receipt(self, batch_id, stage, source="s1", evidence="queued", session=S, **kw):
        return batches.receipt(self.store, self.log, "c1", ARC, G, session, batch_id, stage, evidence, source, **kw)

    def events(self, name):
        return [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == name]

    def unread(self):
        return [e["id"] for e in bridge.unread(self.store, "c1", SEATED, G)]

    def switch(self, transport):
        epoch = batches.fence(self.store, self.log, "c1", ARC, transport)
        self.assertTrue(batches.enable(self.store, self.log, "c1", ARC, transport, epoch))
        return epoch


class Ownership(Transport):
    def test_a_chair_with_no_epoch_is_the_legacy_hook_and_a_batch_records_its_hash(self):
        self.mail()
        got = self.make()
        self.assertEqual(got["body_sha256"], sha(got["text"]))
        meta = self.events("batch")[0]["meta"]
        self.assertEqual((meta["transport"], meta["epoch"], meta["body_sha256"]), ("hook", 0, sha(got["text"])))

    def test_between_fence_and_enable_nobody_delivers_and_a_crash_there_leaves_it_paused(self):
        self.mail()
        epoch = batches.fence(self.store, self.log, "c1", ARC, NATIVE)
        self.assertEqual(epoch, 1)
        self.assertIsNone(self.make())                                       # the legacy hook is paused
        self.assertIsNone(self.make(transport=NATIVE, epoch=epoch))           # and so is the new transport, not yet enabled
        self.assertEqual(self.events("batch"), [])

    def test_enable_takes_only_the_newest_fenced_epoch_for_that_transport_once(self):
        first = batches.fence(self.store, self.log, "c1", ARC, NATIVE)
        second = batches.fence(self.store, self.log, "c1", ARC, NATIVE)       # a new fence supersedes
        self.assertFalse(batches.enable(self.store, self.log, "c1", ARC, NATIVE, first))
        self.assertFalse(batches.enable(self.store, self.log, "c1", ARC, APPSERVER, second))
        self.assertTrue(batches.enable(self.store, self.log, "c1", ARC, NATIVE, second))
        self.assertFalse(batches.enable(self.store, self.log, "c1", ARC, NATIVE, second))     # already enabled

    def test_once_native_holds_the_chair_the_hook_makes_and_acks_nothing(self):
        self.mail()
        legacy = self.make()
        epoch = self.switch(NATIVE)
        self.assertIsNone(self.make())
        self.assertFalse(self.ack(legacy["batch_id"]))
        self.assertEqual(self.unread(), legacy["ids"])
        got = self.make(transport=NATIVE, epoch=epoch)               # the hook's offered batch closes; native makes its own
        self.assertEqual(got["ids"], legacy["ids"])
        self.assertNotEqual(got["batch_id"], legacy["batch_id"])
        self.assertEqual([e["meta"]["via"] for e in self.events("batch_acked")], ["switch"])
        self.assertEqual(self.events("delivered"), [])

    def test_a_native_receipt_or_ack_naming_the_hooks_batch_marks_nothing(self):
        """REV room:168674: the caller holds the chair, but the held batch was offered by the hook at epoch 0."""
        self.mail()
        legacy = self.make()
        epoch = self.switch(NATIVE)
        native = dict(transport=NATIVE, epoch=epoch, body_sha256=legacy["body_sha256"])
        self.assertFalse(self.receipt(legacy["batch_id"], "accepted", **native))
        self.assertFalse(self.ack(legacy["batch_id"], **native))
        self.assertEqual((self.unread(), self.events("batch_receipt"), self.events("batch_acked")), (legacy["ids"], [], []))

    def test_a_hook_cannot_omit_its_epoch_once_any_epoch_exists_and_a_stale_hook_batch_is_dead(self):
        """REV room:168674: after native and a switch back, only a hook naming the new epoch acts, and only on its own."""
        self.mail()
        old = self.make()                                           # the hook at epoch 0
        self.switch(NATIVE)
        back = self.switch("hook")                                  # epoch 2: the hook holds the chair again
        self.assertEqual(back, 2)
        self.assertIsNone(self.make())                              # a stale hook that names no epoch
        self.assertIsNone(self.make(epoch=0))
        self.assertFalse(self.ack(old["batch_id"]))
        self.assertFalse(self.ack(old["batch_id"], transport="hook", epoch=back))      # right holder, but epoch 0's batch
        fresh = self.make(epoch=back)
        self.assertEqual(fresh["ids"], old["ids"])
        self.assertNotEqual(fresh["batch_id"], old["batch_id"])
        self.assertTrue(self.ack(fresh["batch_id"], epoch=back))
        self.assertEqual(self.unread(), [])

    def test_a_chair_with_no_record_accepts_epoch_zero_or_none_for_the_hook_only(self):
        self.mail()
        self.assertTrue(self.make(epoch=0))
        self.assertTrue(self.make(epoch=None))
        self.assertIsNone(self.make(transport=NATIVE, epoch=0))

    def test_ownership_is_per_chair_across_sessions(self):
        epoch = self.switch(NATIVE)
        self.mail()
        self.assertIsNone(self.make(session="S2"))                           # a new session does not reset the owner
        self.assertTrue(self.make(session="S2", transport=NATIVE, epoch=epoch))

    def test_a_wrong_epoch_or_transport_is_refused(self):
        epoch = self.switch(NATIVE)
        self.mail()
        for kw in ({"transport": NATIVE, "epoch": epoch + 1}, {"transport": NATIVE, "epoch": epoch - 1},
                   {"transport": APPSERVER, "epoch": epoch}, {"transport": NATIVE}):
            with self.subTest(kw=kw):
                self.assertIsNone(self.make(**kw))


class Receipts(Transport):
    def native_batch(self, body="switch now"):
        self.epoch = self.switch(NATIVE)
        self.mail(body)
        self.got = self.make(transport=NATIVE, epoch=self.epoch)
        return self.got

    def native(self, **kw):
        return dict(transport=NATIVE, epoch=self.epoch, body_sha256=self.got["body_sha256"], **kw)

    def test_a_queued_submit_is_evidence_only_ids_stay_unread_and_it_is_not_resent(self):
        got = self.native_batch()
        self.assertTrue(self.receipt(got["batch_id"], "accepted", **self.native()))
        self.assertEqual(self.unread(), got["ids"])                          # nothing read
        self.assertEqual(self.events("delivered"), [])
        self.assertEqual(self.events("batch_acked"), [])
        self.assertIsNone(self.make(transport=NATIVE, epoch=self.epoch))     # accepted: not re-sent, new mail waits
        self.mail("later", kind="say")
        self.assertIsNone(self.make(transport=NATIVE, epoch=self.epoch))
        self.assertEqual(len(self.events("batch")), 1)

    def test_an_ambiguous_submit_is_never_resent_until_evidence_acks_it(self):
        got = self.native_batch()
        self.assertTrue(self.receipt(got["batch_id"], "ambiguous", evidence="timeout", **self.native()))
        for _ in range(2):
            self.assertIsNone(self.make(transport=NATIVE, epoch=self.epoch))
        self.assertEqual(self.unread(), got["ids"])
        self.assertTrue(self.ack(got["batch_id"], via="inspection", evidence="inspection", **self.native()))
        self.assertEqual(self.unread(), [])

    def test_a_successor_session_is_not_blocked_by_an_ambiguous_batch(self):
        got = self.native_batch()
        self.receipt(got["batch_id"], "ambiguous", evidence="timeout", **self.native())
        fresh = self.make(session="S2", transport=NATIVE, epoch=self.epoch)
        self.assertEqual(fresh["ids"], got["ids"])
        self.assertNotEqual(fresh["batch_id"], got["batch_id"])

    def test_a_duplicate_source_is_one_record_and_a_new_source_is_another(self):
        got = self.native_batch()
        self.assertTrue(self.receipt(got["batch_id"], "accepted", source="a", **self.native()))
        self.assertFalse(self.receipt(got["batch_id"], "accepted", source="a", **self.native()))
        self.assertTrue(self.receipt(got["batch_id"], "accepted", source="b", **self.native()))
        self.assertEqual(len(self.events("batch_receipt")), 2)

    def keys(self):
        return sorted(self.log.receipt_keys())

    def test_each_receipt_also_writes_its_shadow_row_and_the_two_agree(self):
        got = self.native_batch()
        self.assertTrue(self.receipt(got["batch_id"], "accepted", source="a", **self.native()))
        self.assertEqual(self.keys(), [(NATIVE, got["batch_id"], "accepted", "a")])
        self.assertEqual(batches.receipt_mismatch(self.store, self.log), {"events_without_row": 0, "rows_without_event": 0})

    def test_one_source_may_write_two_stages_of_one_batch_in_the_legacy_path_and_the_shadow(self):
        got = self.native_batch()
        self.assertTrue(self.receipt(got["batch_id"], "ambiguous", evidence="timeout", source="s", **self.native()))
        self.assertTrue(self.receipt(got["batch_id"], "accepted", source="s", **self.native()))     # the pair the old key refused
        self.assertEqual(len(self.events("batch_receipt")), 2)
        self.assertEqual(self.keys(), sorted([(NATIVE, got["batch_id"], "ambiguous", "s"), (NATIVE, got["batch_id"], "accepted", "s")]))
        self.assertEqual(batches.receipt_mismatch(self.store, self.log), {"events_without_row": 0, "rows_without_event": 0})
        self.assertNotIn("receipts_shadow", self.store.errors)

    def test_the_event_and_its_shadow_row_commit_together_or_not_at_all(self):
        got = self.native_batch()
        real = db.Tx.run

        def boom(tx, sql, args=()):
            if "delivery_receipts" in sql:
                raise RuntimeError("disk")
            return real(tx, sql, args)

        db.Tx.run = boom
        try:
            with self.assertRaises(RuntimeError):
                self.receipt(got["batch_id"], "accepted", **self.native())
        finally:
            db.Tx.run = real
        self.assertEqual((self.events("batch_receipt"), self.keys(), self.log.pending), ([], [], set()))

    def test_a_shadow_refusal_never_fails_the_legacy_receipt_and_is_recorded(self):
        got = self.native_batch()
        self.log._conn.execute("INSERT INTO delivery_receipts(ts, chair, batch_id, stage, evidence, source, transport)"
                               " VALUES ('t', 'c1', ?, 'accepted', 'x', 'dup', ?)", (got["batch_id"], NATIVE))
        self.assertTrue(self.receipt(got["batch_id"], "accepted", source="dup", **self.native()))    # the events decide
        self.assertEqual(len(self.events("batch_receipt")), 1)
        self.assertIn("receipts_shadow", self.store.errors)
        self.assertEqual(batches.receipt_mismatch(self.store, self.log), {"events_without_row": 0, "rows_without_event": 0})

    def test_the_mismatch_counts_each_side_and_changes_nothing(self):
        got = self.native_batch()
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, body="batch_receipt c1",
                  meta={"event": "batch_receipt", "chair": "c1", "batch_id": got["batch_id"], "stage": "accepted",
                        "source": "only-event", "transport": NATIVE})
        self.log._conn.execute("INSERT INTO delivery_receipts(ts, chair, batch_id, stage, evidence, source, transport)"
                               " VALUES ('t', 'c1', 'room:1', 'accepted', 'x', 'only-row', 'hook')")
        before = (self.unread(), len(self.log.since(0)))
        self.assertEqual(batches.receipt_mismatch(self.store, self.log), {"events_without_row": 1, "rows_without_event": 1})
        self.assertEqual((self.unread(), len(self.log.since(0))), before)

    def test_a_native_receipt_needs_the_exact_hash(self):
        got = self.native_batch()
        base = dict(transport=NATIVE, epoch=self.epoch)
        for hash_ in (None, sha(got["text"][:-1]), sha("other")):
            with self.subTest(hash_=hash_):
                self.assertFalse(self.receipt(got["batch_id"], "accepted", body_sha256=hash_, **base))
                self.assertFalse(self.ack(got["batch_id"], body_sha256=hash_, **base))
        self.assertEqual((self.events("batch_receipt"), self.events("batch_acked")), ([], []))
        self.assertTrue(self.ack(got["batch_id"], **self.native(), evidence="content", source="t1"))

    def test_a_receipt_from_the_wrong_generation_session_epoch_or_batch_leaves_the_intent_pending(self):
        got = self.native_batch()
        for label, call in (
                ("session", lambda: self.receipt(got["batch_id"], "accepted", session="S2", **self.native())),
                ("epoch", lambda: self.receipt(got["batch_id"], "accepted", **dict(self.native(), epoch=self.epoch + 1))),
                ("transport", lambda: self.receipt(got["batch_id"], "accepted", **dict(self.native(), transport=APPSERVER))),
                ("batch", lambda: self.receipt("room:0", "accepted", **self.native())),
                ("stage", lambda: self.receipt(got["batch_id"], "presented", **self.native())),
                ("no source", lambda: self.receipt(got["batch_id"], "accepted", source="", **self.native()))):
            with self.subTest(label):
                self.assertFalse(call())
        self.assertEqual(self.events("batch_receipt"), [])
        self.assertEqual(self.make(transport=NATIVE, epoch=self.epoch)["batch_id"], got["batch_id"])   # still offered

    def test_the_legacy_hook_receipt_carries_no_hash_and_is_labelled_by_its_evidence(self):
        self.mail()
        got = self.make()
        self.assertTrue(self.ack(got["batch_id"], via="stop", evidence="hook_emitted", source="tu1"))
        meta = self.events("batch_acked")[0]["meta"]
        self.assertEqual((meta["transport"], meta["evidence"], meta["source"]), ("hook", "hook_emitted", "tu1"))


class Rendering(Transport):
    def test_a_held_batch_is_resent_with_the_same_exact_text(self):
        self.mail("one")
        a = self.make()
        b = self.make()
        self.assertEqual((b["batch_id"], b["text"], b["body_sha256"]), (a["batch_id"], a["text"], a["body_sha256"]))

    def test_an_inbox_read_of_part_of_a_batch_closes_it_and_a_fresh_one_has_its_own_hash(self):
        first, second = self.mail("one"), self.mail("two", kind="say")
        a = self.make()
        self.assertEqual(a["ids"], [first["id"], second["id"]])
        bridge.deliver(self.store, self.log, "c1", ARC, [first["id"]], "inbox", generation=G)
        b = self.make()
        self.assertEqual(b["ids"], [second["id"]])
        self.assertNotEqual((b["batch_id"], b["body_sha256"]), (a["batch_id"], a["body_sha256"]))
        self.assertEqual([e["meta"]["via"] for e in self.events("batch_acked")], ["read"])
        self.assertFalse(self.ack(a["batch_id"]))                            # the old one cannot be acked now

    def test_a_partial_read_leaves_an_accepted_batch_waiting(self):
        epoch = self.switch(NATIVE)
        first, second = self.mail("one"), self.mail("two", kind="say")
        a = self.make(transport=NATIVE, epoch=epoch)
        self.receipt(a["batch_id"], "accepted", transport=NATIVE, epoch=epoch, body_sha256=a["body_sha256"])
        bridge.deliver(self.store, self.log, "c1", ARC, [first["id"]], "inbox", generation=G)
        self.assertIsNone(self.make(transport=NATIVE, epoch=epoch))          # still accepted, not re-sent
        bridge.deliver(self.store, self.log, "c1", ARC, [second["id"]], "inbox", generation=G)
        self.assertIsNone(self.make(transport=NATIVE, epoch=epoch))          # all read: it closes, nothing waits
        self.assertEqual([e["meta"]["via"] for e in self.events("batch_acked")], ["read"])


class CodexAppserver(Transport):
    """The same contract with Codex's evidence: turn/start's id is accepted (not read), progress of THAT turn reads."""

    def sent_batch(self):
        self.epoch = self.switch(APPSERVER)
        self.mail()
        self.got = self.make(transport=APPSERVER, epoch=self.epoch)
        return self.got

    def test_turn_start_is_accepted_and_only_correlated_progress_reads(self):
        got = self.sent_batch()
        kw = dict(transport=APPSERVER, epoch=self.epoch, body_sha256=got["body_sha256"])
        self.assertTrue(self.receipt(got["batch_id"], "accepted", evidence="turn_start", source="turn-1", **kw))
        batches.sent(self.store, self.log, "c1", ARC, G, S, got["batch_id"], "turn-1", body_sha256=got["body_sha256"])
        self.assertFalse(batches.settle_progress(self.store, self.log, "c1", ARC, G, S, transport=APPSERVER, epoch=self.epoch))
        self.assertEqual(self.unread(), got["ids"])
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, body="item",
                  meta=dict(event="item", chair="c1", turn="turn-1", item="agentMessage"))
        self.assertTrue(batches.settle_progress(self.store, self.log, "c1", ARC, G, S, transport=APPSERVER, epoch=self.epoch))
        self.assertEqual(self.unread(), [])
        meta = self.events("batch_acked")[0]["meta"]
        self.assertEqual((meta["transport"], meta["evidence"], meta["source"]), (APPSERVER, "turn_progress", "turn-1"))

    def test_progress_without_the_submitted_hash_reads_nothing_on_a_native_transport(self):
        got = self.sent_batch()
        batches.sent(self.store, self.log, "c1", ARC, G, S, got["batch_id"], "turn-1")        # no hash recorded
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, body="item",
                  meta=dict(event="item", chair="c1", turn="turn-1", item="agentMessage"))
        self.assertFalse(batches.settle_progress(self.store, self.log, "c1", ARC, G, S, transport=APPSERVER, epoch=self.epoch))
        self.assertEqual(self.unread(), got["ids"])

    def test_a_restart_replays_the_receipt_stage_and_the_epoch(self):
        got = self.sent_batch()
        self.receipt(got["batch_id"], "ambiguous", evidence="timeout", source="t",
                     transport=APPSERVER, epoch=self.epoch, body_sha256=got["body_sha256"])
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual(batches._active(fresh, "c1"), (APPSERVER, self.epoch, True))
        self.assertIsNone(batches.make(fresh, self.log, "c1", ARC, SEATED, G, S, "wake", transport=APPSERVER, epoch=self.epoch))
        self.assertEqual(batches._stage(fresh, batches._open(fresh, "c1", G, S)), "ambiguous")


if __name__ == "__main__":
    unittest.main()
