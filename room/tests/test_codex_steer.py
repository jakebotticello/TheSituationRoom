"""G50: a busy Codex chair's mail is steered, never lost and never sent twice (orch GO 755001, revw PLAN 754974).

The ring of item facts in CodexChair, the capability gate and the heard feed in Occupancy, and the claimed steer:
acceptance by the reply or by the batch's own echo in either order, an ack only for an item that STARTED after the echo, an
unanswered request that stays unresolved, and a refusal that never calls batches.release.

    python -m unittest room.tests.test_codex_steer
"""
import dataclasses
import pathlib
import re
import tempfile
import threading
import unittest

from room import batches, bridge, codex, db, mcp
from room.adapter import AdapterError
from room.occupancy import QUIET_WAKE_S, Occupancy
from room.seating import Seating
from room.store import Store
from room.tests.test_occupancy import FakeAdapter, FakeHandle

ARC = "T_arc"
SEATED = 1.0


class Ring(unittest.TestCase):
    """CodexChair's ring, on a bare object: only the state the ring methods read."""

    def chair(self):
        c = codex.CodexChair.__new__(codex.CodexChair)
        c._turns, c._rings, c._ring_seq, c._done = threading.Lock(), {}, 0, set()
        return c

    @staticmethod
    def item(c, method, turn, kind, text=None):
        item = {"id": f"i{c._ring_seq}", "type": kind}
        if text is not None:
            item["content"] = [{"type": "text", "text": text}]
        c._ring_note(method, {"turnId": turn, "item": item})

    def test_a_user_message_keeps_the_claim_ids_it_carries_and_nothing_else(self):
        c = self.chair()
        self.item(c, "item/started", "T1", "userMessage", "ROOM: 1 order\n\n[room claim room:77] and [room claim room:78]")
        facts, dropped = c.ring_view("T1")
        self.assertEqual(facts[0]["claims"], ("room:77", "room:78"))
        self.assertEqual(set(facts[0]), {"id", "type", "started", "end", "claims", "seq"})
        self.assertEqual(dropped, 0)

    def test_an_unpinned_ring_ends_with_its_turn_and_a_pinned_one_outlives_it(self):
        c = self.chair()
        self.item(c, "item/started", "T1", "reasoning")
        self.item(c, "item/started", "T2", "reasoning")
        c.ring_pin("T2")
        for turn in ("T1", "T2"):
            c._ring_note("turn/completed", {"turn": {"id": turn, "status": "completed"}})
        self.assertIsNone(c.ring_view("T1"))
        facts, _ = c.ring_view("T2")
        self.assertEqual([f["end"] for f in facts], [None, "completed"])
        c._done.add("T2")
        c.ring_pin("T2", False)
        self.assertIsNone(c.ring_view("T2"))

    def test_a_ring_holds_64_and_counts_what_it_dropped(self):
        c = self.chair()
        c.ring_pin("T1")
        for _ in range(70):
            self.item(c, "item/started", "T1", "reasoning")
        facts, dropped = c.ring_view("T1")
        self.assertEqual((len(facts), dropped), (64, 6))

    def test_a_pin_before_any_item_keeps_a_fast_turns_whole_story(self):
        c = self.chair()
        c.ring_pin("T1")
        self.item(c, "item/started", "T1", "userMessage", "[room claim room:9]")
        c._ring_note("turn/completed", {"turn": {"id": "T1", "status": "completed"}})
        self.assertEqual(len(c.ring_view("T1")[0]), 2)

    def test_steer_names_the_frozen_turn_not_the_running_one(self):
        c = self.chair()
        c.thread_id, c.turn_id, sent = "th", "T2", []
        c._need_thread = lambda: None
        c.rpc = type("R", (), {"request": lambda self, m, p, **k: sent.append((m, p)) or {"turnId": p["expectedTurnId"]}})()
        self.assertEqual(c.steer("x", "T1"), {"turnId": "T1"})
        self.assertEqual(sent[0][1]["expectedTurnId"], "T1")


class SteerAdapter(FakeAdapter):
    vendor, wake_busy = "codex", "steer"

    def __init__(self, ws):
        super().__init__(ws)
        self.turn, self.sent, self.reply, self.err, self.facts, self.pinned = "T1", [], "same", None, [], set()
        self.delivered, self.dropped = [], 0

    def deliver(self, h, text):
        self.delivered.append(text)                          # a turn/start: never expected for a busy chair
        return {"turn": "NEW"}

    def turn_of(self, h):
        return self.turn

    def steer(self, h, text, turn):
        self.sent.append((turn, text))
        if self.err is not None:
            raise self.err
        return turn if self.reply == "same" else self.reply

    def ring(self, h, turn):
        return (list(self.facts), self.dropped) if turn in self.pinned or self.facts else None

    def ring_pin(self, h, turn, on=True):
        (self.pinned.add if on else self.pinned.discard)(turn)

    def fact(self, kind, started=True, claims=(), end=None):
        self.facts.append({"id": None, "type": kind, "started": started, "end": end, "claims": claims,
                           "seq": len(self.facts) + 1})


class Steer(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.ws = self.dir / "work"
        self.ws.mkdir()
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        self.seating.workspace = lambda chair: str(self.ws)
        self.a = SteerAdapter(self.ws)
        self.now = [1000.0]
        self.occ = Occupancy(self.seating, {"x1": self.a}, self.chairs, self.room, clock=lambda: self.now[0],
                             stopper=lambda fn: fn())
        self.room.occupancy = self.occ
        self.occ.spawn("x1", "http://o")
        self.ref = self.occ.ref("x1")
        self.a.states[id(self.ref.handle)] = "busy"

    def rows(self, name):
        with self.store.lock:
            return [e["meta"] for e in self.store.events.values() if (e.get("meta") or {}).get("event") == name]

    def mail(self, body="stop and read the order"):
        return db.record(self.log, self.store, frm="oc", to=["x1"], kind="order", arc=ARC, body=body)

    def claim(self):
        self.mail()
        got = self.occ.wake_payload(self.store, self.log, "x1", ARC, SEATED, self.ref.generation, self.ref.session_id)
        self.assertIsNotNone(got)
        return got

    def deliver(self, got):
        return self.occ.deliver("x1", bridge.wake_text(1, got["text"]))

    def settle(self):
        self.occ._steer_settle("x1", self.store, self.log, ARC, self.ref, self.a)

    def acked(self):
        return self.rows("batch_acked")

    # ---- the gate and the feed
    def test_a_busy_codex_chair_is_wakeable_on_a_tool_boundary_or_after_the_quiet_window(self):
        self.assertFalse(self.occ.wakeable("x1", "busy"))
        self.occ.want_steer("x1", self.ref.generation)
        self.assertTrue(self.occ.wakeable("x1", "busy"))
        self.occ._steer_wanted.clear()
        self.now[0] += QUIET_WAKE_S
        self.assertTrue(self.occ.wakeable("x1", "busy"))
        self.assertFalse(self.occ.wakeable("x1", "failed"))

    def test_a_vendor_with_no_busy_wake_is_never_wakeable_busy(self):
        self.a.wake_busy = None
        self.a.vendor = "other"
        self.now[0] += QUIET_WAKE_S * 3
        self.occ.want_steer("x1", self.ref.generation)
        self.assertFalse(self.occ.wakeable("x1", "busy"))

    def test_the_current_generation_is_heard_and_a_stale_one_is_counted_in_one_row(self):
        self.now[0] += QUIET_WAKE_S
        self.assertTrue(self.occ.heard_codex("x1", self.ref.generation))
        self.assertLess(self.occ.quiet_s("x1"), 1)
        for _ in range(5):
            self.assertFalse(self.occ.heard_codex("x1", self.ref.generation + 7))
        self.occ.want_steer("x1", self.ref.generation + 7)
        self.assertNotIn("x1", self.occ._steer_wanted)
        rows = self.rows("stale_codex_events")
        self.assertEqual(len(rows), 1, "one aggregate row, not one per notification")

    # ---- the steer
    def test_the_claim_is_made_before_the_send_and_the_send_names_the_frozen_turn(self):
        got = self.claim()
        self.assertFalse(got["turn_ack"])
        self.assertEqual(len(self.rows("batch_claim")), 1)
        self.a.turn = "T2"                                  # the running turn moves on after the freeze
        self.deliver(got)
        self.assertEqual(self.a.sent[0][0], "T1")
        self.assertIn(f"[room claim {got['claim_id']}]", self.a.sent[0][1])
        rows = self.rows("batch_receipt")
        self.assertEqual([(r["stage"], r["evidence"]) for r in rows], [("accepted", "rpc_reply")])

    def test_no_running_turn_claims_nothing(self):
        self.mail()
        self.a.turn = None
        self.assertIsNone(self.occ.wake_payload(self.store, self.log, "x1", ARC, SEATED, 1, self.ref.session_id))
        self.assertEqual(self.rows("batch_claim"), [])

    def test_a_busy_codex_predecessor_is_claimed_against_its_own_turn_and_generation(self):
        pa = SteerAdapter(self.ws)
        pa.turn = "TP"
        prev = dataclasses.replace(self.ref, generation=self.ref.generation + 6, session_id="prev-session", handle=FakeHandle(7),
                                   role="prev", adapter=pa)
        pa.states[id(prev.handle)] = "busy"
        self.occ._set("x1", "prev", prev)
        db.record(self.log, self.store, frm="oc", to=["x1.prev"], kind="order", arc=ARC, body="finish the handoff")
        got = self.occ.wake_payload(self.store, self.log, "x1.prev", ARC, SEATED, prev.generation, prev.session_id)
        self.assertIsNotNone(got)
        pend = self.occ._steer_pending["x1.prev"]
        self.assertEqual((pend["turn"], pend["generation"], pend["handle"]), ("TP", prev.generation, prev.handle))
        self.assertNotEqual(prev.generation, self.ref.generation)
        self.assertEqual(self.a.sent, [])

    def test_a_predecessor_with_no_occupant_or_adapter_claims_nothing(self):
        db.record(self.log, self.store, frm="oc", to=["x1.prev"], kind="order", arc=ARC, body="finish the handoff")
        self.assertIsNone(self.occ._claim_steer(self.store, self.log, "x1.prev", ARC, SEATED, 1, "prev-session"))
        prev = dataclasses.replace(self.ref, generation=7, session_id="prev-session", handle=None, role="prev")
        self.occ._set("x1", "prev", prev)
        self.assertIsNone(self.occ._claim_steer(self.store, self.log, "x1.prev", ARC, SEATED, 7, "prev-session"))
        self.assertEqual(self.rows("batch_claim"), [])

    def test_a_late_tool_finish_and_a_failed_end_prove_nothing_but_a_start_after_the_echo_acks(self):
        got = self.claim()
        self.a.fact("commandExecution")                      # started BEFORE the steer
        self.deliver(got)
        self.a.fact("commandExecution", started=False)       # ...and finishing after the reply
        self.settle()
        self.assertEqual(self.acked(), [])
        self.a.fact("userMessage", claims=(got["claim_id"],))
        self.settle()
        self.assertEqual(self.acked(), [], "the echo alone is acceptance, not progress")
        self.a.fact("turn", started=False, end="failed")
        self.settle()
        self.assertEqual(self.acked(), [], "a failed ending is not progress")
        self.a.fact("reasoning")
        self.settle()
        self.assertEqual([r["evidence"] for r in self.acked()], ["steer_progress"])
        self.assertNotIn("x1", self.occ._steer_open)
        self.assertEqual(self.a.pinned, set())

    def test_a_successful_end_after_the_echo_acks(self):
        got = self.claim()
        self.deliver(got)
        self.a.fact("userMessage", claims=(got["claim_id"],))
        self.a.fact("turn", started=False, end="completed")
        self.settle()
        self.assertEqual(len(self.acked()), 1)

    def test_the_echo_before_the_reply_names_itself_as_the_evidence(self):
        got = self.claim()
        self.a.reply = "OTHER"                               # a reply that does not name the frozen turn is not acceptance
        self.deliver(got)
        self.assertEqual(self.rows("batch_receipt"), [])
        self.a.fact("userMessage", claims=(got["claim_id"],))
        self.settle()
        self.assertEqual([(r["stage"], r["evidence"]) for r in self.rows("batch_receipt")], [("accepted", "echo")])

    def test_a_fast_turn_that_ends_before_the_reply_is_still_acked_from_the_pinned_ring(self):
        got = self.claim()
        for f in (("userMessage", True, (got["claim_id"],), None), ("reasoning", True, (), None), ("turn", False, (), "completed")):
            self.a.fact(f[0], started=f[1], claims=f[2], end=f[3])
        self.deliver(got)
        self.settle()
        self.assertEqual(len(self.acked()), 1)

    def test_an_unanswered_steer_is_unknown_never_resent_and_not_released_by_a_turn_end(self):
        got = self.claim()
        err = AdapterError("turn/steer: no reply in 60s")
        err.unanswered = True
        self.a.err = err
        echo = self.deliver(got)
        self.assertIn("maybe_typed", echo)
        self.assertEqual([(r["stage"], r["evidence"]) for r in self.rows("batch_receipt")], [("ambiguous", "no_reply")])
        self.a.fact("turn", started=False, end="completed")  # the turn ended and no echo was ever seen
        self.settle()
        self.assertEqual(self.acked(), [])
        self.assertTrue(batches.unresolved(self.store, "x1"))
        self.mail("another")
        self.assertIsNone(self.occ.wake_payload(self.store, self.log, "x1", ARC, SEATED, 1, self.ref.session_id),
                          "a standing claim blocks any new batch: nothing is sent twice")
        self.assertEqual(len(self.a.sent), 1)

    def test_an_unanswered_steer_is_still_settled_by_its_echo_and_progress(self):
        got = self.claim()
        err = AdapterError("no reply")
        err.unanswered = True
        self.a.err = err
        self.deliver(got)
        self.a.fact("userMessage", claims=(got["claim_id"],))
        self.a.fact("reasoning")
        self.settle()
        self.assertEqual(len(self.acked()), 1)

    def test_a_refusal_is_logged_the_claim_stands_and_release_is_never_called(self):
        got = self.claim()
        self.a.err = AdapterError("expected turn id does not match")
        with self.assertRaises(AdapterError):
            self.deliver(got)
        self.assertEqual(len(self.rows("steer_refused")), 1)
        self.assertEqual(self.rows("batch_released"), [])
        self.assertTrue(batches.unresolved(self.store, "x1"))
        self.assertNotIn("x1", self.occ._steer_open)
        self.assertEqual(self.a.pinned, set())

    def test_ownership_that_moved_after_the_claim_sends_nothing_and_leaves_the_claim_standing(self):
        for move in ("fence", "session"):
            with self.subTest(move=move):
                self.setUp()
                got = self.claim()
                if move == "fence":
                    batches.fence(self.store, self.log, "x1", ARC, "native")        # another transport takes the chair
                else:
                    self.occ._steer_pending["x1"]["session"] = "another-session"
                with self.assertRaises(AdapterError):
                    self.deliver(got)
                self.assertEqual((self.a.sent, self.a.delivered, self.rows("batch_receipt")), ([], [], []),
                                 "no vendor call and no receipt")
                self.assertEqual(len(self.rows("steer_not_sent")), 1)
                self.assertEqual(self.rows("batch_released"), [])
                self.assertTrue(batches.unresolved(self.store, "x1"), "the claim stands for OC")
                self.assertEqual(self.a.pinned, set())

    def test_a_replaced_occupant_drops_the_open_attempt_without_acking(self):
        got = self.claim()
        self.deliver(got)
        self.occ._steer_open["x1"]["generation"] += 1
        self.a.fact("userMessage", claims=(got["claim_id"],))
        self.a.fact("reasoning")
        self.settle()
        self.assertEqual(self.acked(), [])
        self.assertNotIn("x1", self.occ._steer_open)

    # ---- the delivery boundary, through the real Waker (revw HOLD 757032)
    def waker(self, seen_texts):
        def inject(chair, text):
            seen_texts.append(text)
            return self.occ.deliver(chair, text)
        return bridge.Waker(inject, payload=lambda *a: self.occ.wake_payload(*a),
                            sent=lambda *a: self.fail("a steer is not a turn the plain progress rule may ack"))

    def pass_(self, waker):
        return waker.pass_(self.store, self.log, "x1", ARC, True, SEATED, generation=self.ref.generation,
                           session=self.ref.session_id)

    def test_a_near_cap_body_is_steered_by_the_pending_claim_never_started_as_a_turn(self):
        self.mail("x" * 8900)
        texts = []
        self.pass_(self.waker(texts))
        claim_id = re.search(r"\[room claim ([^\]]+)\]", self.a.sent[0][1]).group(1)
        self.assertNotIn(claim_id, texts[0], "the wake text lost the batch, and with it the claim line")
        self.assertEqual([(t, claim_id in s) for t, s in self.a.sent], [("T1", True)])
        self.assertEqual(self.a.delivered, [], "no turn/start into the busy chair")
        self.assertEqual(self.occ._steer_pending, {})

    def test_a_busy_chair_with_no_claim_is_refused_at_the_boundary_and_its_mail_stays_unannounced(self):
        self.mail()
        w = self.waker([])
        with self.assertRaises(AdapterError) as cm:
            self.occ.deliver("x1", "a bare wake")
        self.assertEqual(cm.exception.status, 409)
        self.occ.wake_payload = lambda *a: None             # the claim could not be made
        with self.assertRaises(AdapterError):
            self.pass_(w)
        self.assertEqual((self.a.delivered, self.a.sent), ([], []))
        self.assertFalse(w._announced.get("x1"), "refused before it was announced, so a later pass still wakes it")

    def test_an_unresolved_claim_holds_a_busy_chair_and_an_idle_one_is_not_held(self):
        err = AdapterError("no reply")
        err.unanswered = True
        got = self.claim()
        self.a.err = err
        self.deliver(got)
        self.mail("a second order at a tool boundary")
        self.assertTrue(self.occ._claim_hold("x1", self.ref, "busy", self.store))
        self.assertFalse(self.occ._claim_hold("x1", self.ref, "idle", self.store))
        self.assertIsNone(self.occ.wake_payload(self.store, self.log, "x1", ARC, SEATED, 1, self.ref.session_id))
        self.assertEqual(len(self.a.sent), 1)

    def test_a_normal_turn_end_after_the_echo_resolves_the_claim_so_the_seat_is_woken_again(self):
        got = self.claim()
        self.deliver(got)
        self.a.fact("userMessage", claims=(got["claim_id"],))
        self.a.fact("turn", started=False, end="completed")
        self.settle()
        self.assertFalse(self.occ._claim_hold("x1", self.ref, "busy", self.store))
        self.assertEqual(batches.unresolved(self.store, "x1"), [])

    # ---- overflow, on the real ring (C1 amended: a retained own echo and the facts after it settle; room:759309)
    def real_ring(self):
        """The adapter's ring seam backed by a real CodexChair ring, so dropped moves only the way the real one does."""
        c = codex.CodexChair.__new__(codex.CodexChair)
        c._turns, c._rings, c._ring_seq, c._done = threading.Lock(), {}, 0, set()
        self.a.ring = lambda h, turn: c.ring_view(turn)
        self.a.ring_pin = lambda h, turn, on=True: c.ring_pin(turn, on)
        return c

    @staticmethod
    def note(c, kind="reasoning", claim=None):
        item = {"id": f"i{c._ring_seq}", "type": kind}
        if claim is not None:
            item["content"] = [{"type": "text", "text": f"ROOM: 1 order\n\n[room claim {claim}]"}]
        c._ring_note("item/started", {"turnId": "T1", "item": item})

    def test_more_than_64_facts_before_the_echo_do_not_stop_the_ack_and_the_seat_is_unheld(self):
        c = self.real_ring()
        for _ in range(70):
            self.note(c)
        got = self.claim()
        self.deliver(got)
        self.note(c, "userMessage", got["claim_id"])
        self.note(c)
        self.assertGreater(c.ring_view("T1")[1], 0, "the ring had already overflowed before the echo")
        self.settle()
        self.assertEqual(len(self.acked()), 1)
        self.assertFalse(self.occ._claim_hold("x1", self.ref, "busy", self.store))
        self.assertNotIn("x1", self.occ._steer_open)
        self.assertFalse(c._rings["T1"]["pinned"])

    def test_an_echo_pushed_off_the_ring_after_it_arrived_is_unknown(self):
        c = self.real_ring()
        got = self.claim()
        self.deliver(got)
        self.note(c, "userMessage", got["claim_id"])
        for _ in range(70):
            self.note(c)
        self.assertNotIn(got["claim_id"], [x for f in c.ring_view("T1")[0] for x in f["claims"]])
        self.settle()
        self.assertEqual(self.acked(), [])
        self.assertTrue(batches.unresolved(self.store, "x1"))

    def test_an_overflowed_ring_with_no_echo_is_unknown(self):
        c = self.real_ring()
        got = self.claim()
        self.deliver(got)
        for _ in range(70):
            self.note(c)
        self.settle()
        self.assertEqual(self.acked(), [])
        self.assertTrue(batches.unresolved(self.store, "x1"))

    # ---- an attempt whose claim is no longer ours is forgotten and unpinned, never acked, released or resent
    def test_a_released_claim_drops_the_open_attempt_and_its_pin(self):
        got = self.claim()
        self.deliver(got)
        self.settle()
        self.assertIn("x1", self.occ._steer_open, "still owned: the open attempt stays")
        self.assertTrue(batches.release(self.store, self.log, "x1", ARC, got["batch_id"], "oc", "room:1"))
        self.settle()
        self.assertNotIn("x1", self.occ._steer_open)
        self.assertEqual(self.a.pinned, set())
        self.assertEqual((self.acked(), len(self.rows("batch_released")), len(self.a.sent)), ([], 1, 1))

    def test_a_batch_acked_before_the_settle_drops_the_open_attempt_and_its_pin(self):
        got = self.claim()
        self.deliver(got)
        pend = self.occ._steer_open["x1"]
        self.assertTrue(batches.ack(self.store, self.log, "x1", ARC, pend["generation"], pend["session"], pend["batch_id"],
                                    via="progress", transport=batches.LEGACY, epoch=pend["epoch"],
                                    body_sha256=pend["body_sha256"]))
        self.settle()
        self.assertNotIn("x1", self.occ._steer_open)
        self.assertEqual(self.a.pinned, set())
        self.assertEqual((len(self.acked()), len(self.a.sent)), (1, 1), "the one ack is the earlier one; nothing resent")

    def test_no_ring_is_unknown_not_an_ack(self):
        got = self.claim()
        self.deliver(got)
        self.a.pinned.clear()
        self.a.facts = []
        self.settle()
        self.assertEqual(self.acked(), [])
        self.assertIn("x1", self.occ._steer_open)


if __name__ == "__main__":
    unittest.main()
