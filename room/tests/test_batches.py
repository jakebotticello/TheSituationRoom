"""Mail batches (U2, oc ruling room:164251, REV room:164586): the delivery stays honest in the LOG, an ack is the only thing
that marks a batch's mail read, and every way a hook can fail ends in a re-send, never a loss.

    python -m unittest room.tests.test_batches
"""
import io
import json
import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import agenthours, batches, bridge, db, hook_batch, hook_prompt, hook_stop, mcp, shim
from room.occupancy import Occupancy
from room.store import Store

ARC = "T_arc"
SEATED = 1.0                    # every event recorded now is the occupant's
G, S = 1, "S1"


class Batches(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.store = Store()
        self.log = db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.tmp / "chair_tokens.json")
        self.chairs.mint("c1")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)

    def mail(self, body="switch now", kind="order", frm="oc"):
        return db.record(self.log, self.store, frm=frm, to=["c1"], kind=kind, arc=ARC, body=body)

    def make(self, via="nudge", generation=G, session=S, store=None):
        return batches.make(store or self.store, self.log, "c1", ARC, SEATED, generation, session, via)

    def ack(self, batch_id, generation=G, session=S):
        return batches.ack(self.store, self.log, "c1", ARC, generation, session, batch_id)

    def events(self, name):
        return [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == name]

    def unread(self, generation=G):
        return [e["id"] for e in bridge.unread(self.store, "c1", SEATED, generation)]

    def test_a_wake_for_a_directed_order_and_the_owners_broadcast_delivers_both_bodies_and_wakes_both_ids(self):
        """G102: the Waker counts the owner's room-wide say, so the batch it rides in must carry it, or it is `woke` but never delivered."""
        order = self.mail("directed order")
        cast = db.record(self.log, self.store, frm="jake", to=["room"], kind="say", arc=ARC, body="TESTING BROADCAST")
        chatter = db.record(self.log, self.store, frm="oc", to=["room"], kind="say", arc=ARC, body="chair chatter")
        typed = []
        def payload(store, log, chair, arc, since, generation, session):      # Occupancy.wake_payload's idle-Codex path
            got = batches.make(store, log, chair, arc, since, generation, session, "wake")
            return dict(got, turn_ack=True) if got else got
        waker = bridge.Waker(lambda chair, text: typed.append(text) or {}, payload=payload)
        waker.pass_(self.store, self.log, "c1", ARC, True, SEATED, G, S)
        [text] = typed
        self.assertIn("directed order", text)
        self.assertIn("TESTING BROADCAST", text)
        self.assertNotIn("chair chatter", text)
        [woke] = self.events("woke")
        self.assertEqual(set(woke["refs"]), {order["id"], cast["id"]})
        self.assertNotIn(chatter["id"], woke["refs"])

    # ---------------- the shape ----------------
    def test_a_batch_carries_whole_bodies_orders_first_and_marks_nothing_read(self):
        say = self.mail("older say", kind="say")
        order = self.mail("act now")
        got = self.make()
        self.assertEqual(got["ids"], [order["id"], say["id"]])
        self.assertLess(got["text"].index("act now"), got["text"].index("older say"))
        self.assertIn("1 order, 1 say waiting from oc", got["text"])
        self.assertEqual(self.unread(), [order["id"], say["id"]])           # carried is not read
        self.assertEqual(self.events("delivered"), [])

    def test_the_header_names_every_sender_once_not_just_the_first(self):
        self.mail("from oc", kind="order", frm="oc")
        self.mail("from the owner", kind="say", frm="jake")
        self.mail("again from oc", kind="say", frm="oc")
        self.assertIn("1 order, 2 says waiting from oc, jake:", self.make()["text"])

    def test_the_pending_batch_is_resent_not_remade_and_new_mail_waits_behind_it(self):
        first = self.mail("one")
        a = self.make()
        later = self.mail("two", kind="say")
        b = self.make()
        self.assertEqual((b["batch_id"], b["ids"]), (a["batch_id"], [first["id"]]))
        self.assertNotIn("two", b["text"])
        self.assertEqual(len(self.events("batch")), 1)
        self.assertTrue(self.ack(a["batch_id"]))
        c = self.make()
        self.assertEqual(c["ids"], [later["id"]])
        self.assertNotEqual(c["batch_id"], a["batch_id"])

    def test_an_ack_marks_the_ids_read_once_and_a_repeat_callback_is_a_no_op(self):
        order = self.mail()
        a = self.make()
        self.assertTrue(self.ack(a["batch_id"]))
        self.assertFalse(self.ack(a["batch_id"]))                           # the repeat
        self.assertEqual(self.unread(), [])
        self.assertIsNone(self.make())
        d = self.events("delivered")
        self.assertEqual([(e["meta"]["via"], e["refs"]) for e in d], [("batch", [order["id"]])])
        self.assertEqual(len(self.events("batch_acked")), 1)

    def test_an_inbox_read_makes_the_pending_batch_moot(self):
        order = self.mail()
        a = self.make()
        bridge.deliver(self.store, self.log, "c1", ARC, [order["id"]], "inbox", generation=G)
        self.assertIsNone(self.make())
        self.assertEqual([e["meta"]["via"] for e in self.events("batch_acked")], ["read"])
        self.assertFalse(self.ack(a["batch_id"]))

    # ---------------- every failure re-sends ----------------
    def test_a_lost_hook_response_resends_the_same_batch(self):
        """The room recorded the batch and the hook never printed it (timeout, crash): no stamp, so the next PostToolUse
        carries no `emitted`, nothing is acked, and the same batch comes again."""
        self.mail("only")
        first = self.room.posttool("c1", generation=G, session=S)
        again = self.room.posttool("c1", generation=G, session=S)
        self.assertEqual((again["batch"], again["nudge"]), (first["batch"], first["nudge"]))
        self.assertEqual(self.events("delivered"), [])

    def test_emit_then_interrupt_acks_nothing(self):
        """A Stop fires only on a clean stop: an interrupted turn leaves the batch pending and the mail unread."""
        order = self.mail()
        got = self.room.posttool("c1", generation=G, session=S)
        self.assertEqual(self.room.stop("c1", generation=G, session=S), {"acked": False})
        self.assertEqual(self.unread(), [order["id"]])
        self.assertEqual(self.room.posttool("c1", generation=G, session=S)["batch"], got["batch"])

    def test_the_next_posttool_or_a_clean_stop_that_names_the_batch_acks_it(self):
        self.mail()
        got = self.room.posttool("c1", generation=G, session=S)
        self.assertIsNone(self.room.posttool("c1", generation=G, session=S, emitted=got["batch"])["nudge"])
        self.assertEqual(self.unread(), [])
        self.mail("two")
        got = self.room.posttool("c1", generation=G, session=S)
        self.assertEqual(self.room.stop("c1", generation=G, session=S, emitted=got["batch"]), {"acked": True})
        self.assertEqual(self.unread(), [])

    def test_a_stale_generation_or_session_callback_acks_nothing(self):
        order = self.mail()
        a = self.make()
        self.assertFalse(self.ack(a["batch_id"], generation=2))
        self.assertFalse(self.ack(a["batch_id"], session="S0"))
        self.assertFalse(self.ack("room:nope"))
        self.assertEqual(self.unread(), [order["id"]])
        self.assertEqual(self.make()["batch_id"], a["batch_id"])           # still pending
        successor = self.make(generation=2, session="S2")                    # another occupant's batch never blocks it
        self.assertNotEqual(successor["batch_id"], a["batch_id"])

    def test_a_daemon_restart_replays_the_log_and_the_batch_is_still_pending(self):
        order = self.mail()
        a = self.make()
        reborn = Store()
        db.replay(self.log, reborn)
        again = self.make(store=reborn)
        self.assertEqual((again["batch_id"], again["ids"]), (a["batch_id"], [order["id"]]))
        self.assertEqual(len(self.events("batch")), 1)

    def test_an_abort_before_the_ack_leaves_the_mail_undelivered_for_replay(self):
        order = self.mail("current generation mail")
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, body="sealed",
                  meta={"event": "carry_over", "chair": "c1", "migration_id": "M1", "generation": G,
                        "ids": [order["id"]], "carry_from": SEATED})
        self.make()
        out = bridge.abort(self.store, self.log, "c1", "M1", None, arc=ARC)
        self.assertEqual((out["undelivered"], out["delivered_to_failed_successor"]), ([order["id"]], []))

    # ---------------- the cap ----------------
    def test_a_first_message_over_the_cap_makes_no_batch_and_stays_unread(self):
        big = self.mail("x" * (batches.CAP_CHARS + 1))
        got = self.make()
        self.assertEqual((got["batch_id"], got["ids"]), (None, []))
        self.assertIn("mcp__room__inbox", got["text"])
        self.assertEqual(self.events("batch"), [])                          # nothing pending, nothing to block later mail
        self.assertEqual(self.unread(), [big["id"]])
        self.assertNotIn("batch", self.room.posttool("c1", generation=G, session=S))

    def test_whole_messages_only_and_the_overflow_is_counted(self):
        ids = [self.mail("y" * 3000, kind="say")["id"] for _ in range(5)]
        got = self.make()
        self.assertLessEqual(len(got["text"]), batches.CAP_CHARS)
        self.assertEqual(got["ids"], ids[:len(got["ids"])])
        self.assertTrue(0 < len(got["ids"]) < 5)
        self.assertIn(batches.OVERFLOW.format(n=5 - len(got["ids"])), got["text"])
        self.assertTrue(self.ack(got["batch_id"]))
        self.assertEqual(self.unread(), ids[len(got["ids"]):])             # the rest waits for its own batch

    # ---------------- the wake ----------------
    def test_only_the_rooms_wake_line_gets_mail_from_the_prompt_hook(self):
        self.mail()
        self.assertEqual(self.room.prompt("c1", "fix the bug please", generation=G, session=S), {"context": None})
        stale = self.room.prompt("c1", "#room: 3 new, below. (Nothing below? Call mcp__room__inbox.) extra",
                                 generation=G, session=S)
        self.assertIn("switch now", stale["context"])
        self.assertNotIn("batch", stale)
        got = self.room.prompt("c1", bridge.WAKE_LINE.format(n=1), generation=G, session=S)
        self.assertIn("switch now", got["context"])
        self.assertTrue(got["batch"])

    def test_claude_wake_crosses_occupancy_and_real_shim_once_then_hook_acks(self):
        mail = self.mail("The owner's visible\nwords", kind="say", frm="jake")
        writes = []
        pty = types.SimpleNamespace(retired=False, write=lambda data: writes.append(data) or len(data))

        def inject(_handle, text):
            answer, _ = shim._answer({"text": text}, pty, "c1", "c1.g1", False)
            self.assertNotIn("error", answer)
            return answer

        occ = object.__new__(Occupancy)
        occ.adapters = {"c1": types.SimpleNamespace(deliver=inject)}
        occ._for = lambda address: (address, "current")
        occ.ref = lambda chair, role: types.SimpleNamespace(handle=object(), stopping=False, booting=None, generation=G, session_id=S)
        occ.ignite = lambda *args, **kw: None
        occ._event = lambda *args, **kw: {"id": "room:inject"}
        occ.typing = set()
        occ._steer_pending = {}
        occ._codex = lambda address: False
        waker = bridge.Waker(lambda chair, text: occ.deliver(chair, text),
                             payload=lambda *args: occ.wake_payload(*args),
                             sent=lambda *args: self.fail("Claude wake must not use Codex turn ack"))
        waker.pass_(self.store, self.log, "c1", ARC, True, SEATED, generation=G, session=S)
        wake = writes[0].decode("utf-8")
        self.assertEqual(writes[1:], [b"\r"])
        self.assertEqual(wake, bridge.WAKE_LINE.format(n=1))   # never the batch: a long typed burst is a paste and eats the CR
        receipt = io.StringIO()
        with mock.patch.dict(os.environ, {"ROOM_CHAIR_DIR": str(self.tmp)}), \
                mock.patch.object(hook_batch, "post", side_effect=lambda route, body:
                                  self.room.prompt("c1", body["prompt"], generation=G, session=S)), \
                mock.patch("sys.stdin", io.StringIO(json.dumps({"prompt": wake, "session_id": S}))), \
                mock.patch("sys.stdout", receipt):
            self.assertEqual(hook_prompt.run(), 0)
            stamp = hook_batch.emitted()
        self.assertIn("The owner's visible", receipt.getvalue())    # the hook carries the batch as context
        self.assertTrue(stamp)
        self.assertEqual(self.room.stop("c1", generation=G, session=S, emitted=stamp), {"acked": True})
        self.assertEqual([(e["meta"]["via"], e["refs"]) for e in self.events("delivered")],
                         [("batch", [mail["id"]])])
        self.assertEqual(self.unread(), [])

    def test_stale_visible_wake_falls_back_without_stamping_new_batch(self):
        self.mail("first", kind="say", frm="jake")
        first = self.room.prompt("c1", bridge.WAKE_LINE.format(n=1), generation=G, session=S)
        old = bridge.wake_text(1, first["context"])
        self.ack(first["batch"])
        later = self.mail("second", kind="say", frm="jake")
        answer = self.room.prompt("c1", old, generation=G, session=S)
        self.assertIn("second", answer["context"])
        self.assertNotIn("batch", answer)
        self.assertEqual(self.unread(), [later["id"]])

    def test_over_cap_wake_is_bare_and_does_not_ack_codex_mail(self):
        body = "x" * (bridge.WAKE_MAX_CHARS - len(bridge.WAKE_LINE.format(n=1)))
        self.assertEqual(len(bridge.wake_text(1, body[:-1])), bridge.WAKE_MAX_CHARS)
        self.assertEqual(bridge.wake_text(1, body), bridge.WAKE_LINE.format(n=1))
        self.mail("held")
        sent = []
        typed = []
        waker = bridge.Waker(lambda chair, text: typed.append(text) or {"turn": "T1"},
                             payload=lambda *args: {"text": body, "batch_id": "room:batch", "turn_ack": True},
                             sent=lambda *args: sent.append(args))
        waker.pass_(self.store, self.log, "c1", ARC, True, SEATED, generation=G, session=S)
        self.assertEqual(typed, [bridge.WAKE_LINE.format(n=1)])
        self.assertLessEqual(len(typed[0]), bridge.WAKE_MAX_CHARS)
        self.assertEqual(sent, [])

    def test_over_cap_claude_wake_is_bare_and_hook_delivers_the_full_batch(self):
        mail = self.mail("x" * 8900, kind="say", frm="jake")
        typed = []
        stub = types.SimpleNamespace(_codex=lambda address: False)
        waker = bridge.Waker(lambda chair, text: typed.append(text) or {},
                             payload=lambda *args: Occupancy.wake_payload(stub, *args),
                             sent=lambda *args: self.fail("Claude wake must not use Codex turn ack"))
        waker.pass_(self.store, self.log, "c1", ARC, True, SEATED, generation=G, session=S)
        self.assertEqual(typed, [bridge.WAKE_LINE.format(n=1)])
        self.assertLessEqual(len(typed[0]), bridge.WAKE_MAX_CHARS)
        answer = self.room.prompt("c1", typed[0], generation=G, session=S)
        self.assertEqual(answer["context"].count("x" * 8900), 1)
        self.assertTrue(answer["batch"])
        self.assertEqual(self.room.stop("c1", generation=G, session=S, emitted=answer["batch"]), {"acked": True})
        self.assertEqual([(e["meta"]["via"], e["refs"]) for e in self.events("delivered")],
                         [("batch", [mail["id"]])])

    def test_claude_wake_keeps_inbox_fallback_when_hook_fails(self):
        mail = self.mail("still visible", kind="say", frm="jake")
        self.assertIsNone(Occupancy.wake_payload(types.SimpleNamespace(_codex=lambda address: False), self.store, self.log,
                                                 "c1", ARC, SEATED, G, S))
        wake = bridge.WAKE_LINE.format(n=1)
        with mock.patch.dict(os.environ, {"ROOM_CHAIR_DIR": str(self.tmp)}), \
                mock.patch.object(hook_batch, "post", side_effect=RuntimeError("room unreachable")), \
                mock.patch("sys.stdin", io.StringIO(json.dumps({"prompt": wake, "session_id": S}))), \
                mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(hook_prompt.main(), 0)
            self.assertIsNone(hook_batch.emitted())
        self.assertIn("mcp__room__inbox", wake)
        self.assertEqual(self.unread(), [mail["id"]])
        self.assertEqual(self.events("delivered"), [])

    # ---------------- Codex: no hooks, the mail rides in the turn ----------------
    def codex_event(self, event, **meta):
        return db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, body=event,
                         meta=dict(event=event, chair="c1", **meta))

    def sent_batch(self, turn="T1"):
        self.mail()
        a = self.make(via="wake")
        batches.sent(self.store, self.log, "c1", ARC, G, S, a["batch_id"], turn)
        return a

    def settle(self):
        return batches.settle_progress(self.store, self.log, "c1", ARC, G, S)

    def test_a_codex_batch_acks_on_the_first_item_of_its_turn(self):
        a = self.sent_batch()
        self.assertFalse(self.settle())                                     # sent, nothing seen yet
        self.codex_event("item", turn="T0", item="agentMessage")            # another turn's item is not this one's
        self.assertFalse(self.settle())
        self.codex_event("item", turn="T1", item="commandExecution")        # the model did something with it
        self.assertTrue(self.settle())
        self.assertEqual(self.unread(), [])
        self.assertEqual([e["meta"]["via"] for e in self.events("batch_acked")], ["progress"])
        self.assertIsNone(self.make(via="wake"))
        self.assertEqual(self.events("batch_acked")[0]["meta"]["batch_id"], a["batch_id"])

    def test_a_late_progress_check_still_acks_after_many_later_sends_and_turns(self):
        for record in ({"item": "agentMessage"}, {"status": "completed"}):
            a = self.sent_batch()
            self.codex_event("turn" if "status" in record else "item", turn="T1", **record)
            for n in range(1, 50):                                          # other batches' sends and turns after the witness
                batches.sent(self.store, self.log, "c1", ARC, G, S, f"room:{10_000 + n}", f"later-{n}")
                self.codex_event("item", turn=f"later-{n}", item="agentMessage")
            self.assertTrue(self.settle(), record)
            self.assertEqual(self.events("batch_acked")[-1]["meta"]["batch_id"], a["batch_id"])

    def test_another_generations_progress_acks_nothing(self):
        self.sent_batch()
        self.codex_event("item", turn="T1", item="agentMessage")
        self.assertFalse(batches.settle_progress(self.store, self.log, "c1", ARC, G + 1, S))
        self.assertEqual(self.events("batch_acked"), [])

    def test_the_wakes_own_user_message_item_acks_nothing(self):
        """REV room:166267: codex.py logs the input as a finished `userMessage` item the moment the turn starts. A turn that
        carries only that and then fails never reached the model, so the mail stays unread and the batch re-sends."""
        a = self.sent_batch()
        order = self.unread()
        self.codex_event("item", turn="T1", item="userMessage")
        self.assertFalse(self.settle())
        self.codex_event("turn", turn="T1", status="failed")
        self.assertFalse(self.settle())
        self.assertEqual(self.unread(), order)
        self.assertEqual(self.make(via="wake")["batch_id"], a["batch_id"])

    def test_a_codex_turn_that_starts_and_dies_resends(self):
        a = self.sent_batch()
        self.codex_event("turn", turn="T1", status="inProgress")
        self.assertFalse(self.settle())
        self.codex_event("turn", turn="T1", status="failed")
        self.assertFalse(self.settle())
        self.assertEqual(self.make(via="wake")["batch_id"], a["batch_id"])

    def test_a_completed_turn_acks_a_codex_batch(self):
        self.sent_batch()
        self.codex_event("turn", turn="T1", status="completed")
        self.assertTrue(self.settle())
        self.assertEqual(self.unread(), [])

    def test_a_batch_whose_turn_was_never_recorded_is_never_acked_by_progress(self):
        self.mail()
        self.make(via="wake")                                               # no sent(): the typed turn is unknown
        self.codex_event("item", turn="T1", item="agentMessage")
        self.assertFalse(self.settle())

    def test_the_wakes_turn_id_comes_out_of_the_adapters_echo(self):
        """Codex's deliver answers {"turn": id} and the occupant adds `inj`: wake_sent must unwrap it, or no batch is ever
        sent-marked and progress never acks."""
        from room.occupancy import Occupancy
        self.mail()
        a = self.make(via="wake")
        Occupancy.wake_sent(self.store, self.log, "c1", ARC, G, S, a["batch_id"], {"turn": "T9", "inj": "room:1"})
        self.assertEqual([e["meta"]["turn"] for e in self.events("batch_sent")], ["T9"])


class ToolTime(unittest.TestCase):
    """P54-19: a long tool call leaves one `tool_time` row at the chair's posttool door; nothing else about the call does."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        chairs = mcp.Chairs(pathlib.Path(self._tmp.name) / "chair_tokens.json")
        chairs.mint("c1")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=chairs)

    def rows(self):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "tool_time"]

    def test_a_call_of_a_minute_or_more_is_one_row_that_carries_no_input_or_output(self):
        self.room.posttool("c1", "toolu_1", "Bash", generation=G, session=S, duration_ms=agenthours.TOOL_TIME_MIN_MS)
        row, = self.rows()
        self.assertEqual(row["meta"], {"event": "tool_time", "chair": "c1", "tool": "Bash", "tool_use_id": "toolu_1",
                                       "duration_ms": agenthours.TOOL_TIME_MIN_MS})
        self.assertEqual((row["kind"], row["to"], row["body"]), ("system", ["room"], "c1 Bash ran 60 s"))

    def test_a_short_an_unusable_or_a_subagents_duration_is_no_row(self):
        for bad in (None, agenthours.TOOL_TIME_MIN_MS - 1, -1, "61000", True, float("nan"), float("inf"), 10 ** 400):
            self.room.posttool("c1", "toolu_1", "Bash", generation=G, session=S, duration_ms=bad)
        self.room.posttool("c1", "toolu_1", "Bash", generation=G, session=S, duration_ms=90_000, agent_id="sub-1")
        self.assertEqual(self.rows(), [])

    def test_a_failed_write_names_itself_and_still_delivers_the_nudge(self):
        with mock.patch.object(mcp.db, "record", side_effect=OSError("disk")), \
                mock.patch.object(self.room, "_batch_answer", return_value={"nudge": "switch now"}):
            answer = self.room.posttool("c1", "toolu_1", "Bash", generation=G, session=S, duration_ms=90_000)
        self.assertEqual(answer, {"nudge": "switch now"})
        self.assertIn("OSError", self.store.errors["tool_time"]["detail"])


class EpochDoors(unittest.TestCase):
    """The hook's doors (mcp posttool, prompt, stop; Codex wake_payload and the pass's settle_progress) name the chair's
    active epoch for it (batches.door_epoch), REV room:175057. Without it a fenced-then-enabled chair's fallback hook is
    refused by `_owns` and its mail is lost silently."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        chairs = mcp.Chairs(pathlib.Path(self._tmp.name) / "chair_tokens.json")
        chairs.mint("c1")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=chairs)
        self.order = db.record(self.log, self.store, frm="oc", to=["c1"], kind="order", arc=ARC, body="switch now")

    def switch(self, transport):
        epoch = batches.fence(self.store, self.log, "c1", ARC, transport)
        self.assertTrue(batches.enable(self.store, self.log, "c1", ARC, transport, epoch))
        return epoch

    def unread(self):
        return [e["id"] for e in bridge.unread(self.store, "c1", SEATED, G)]

    def posttool(self, **kw):
        return self.room.posttool("c1", generation=G, session=S, **kw)

    def stop(self, batch):
        return self.room.stop("c1", generation=G, session=S, emitted=batch)

    def wake(self):
        return self.room.prompt("c1", bridge.WAKE_LINE.format(n=1), generation=G, session=S)

    def test_the_epoch_a_door_names_is_the_active_one_only_while_the_hook_holds_the_chair(self):
        self.assertEqual(batches.door_epoch(self.store, "c1"), 0)
        epoch = batches.fence(self.store, self.log, "c1", ARC, "native")
        self.assertIsNone(batches.door_epoch(self.store, "c1"))
        batches.enable(self.store, self.log, "c1", ARC, "native", epoch)
        self.assertIsNone(batches.door_epoch(self.store, "c1"))
        self.assertEqual(self.switch("hook"), 2)
        self.assertEqual(batches.door_epoch(self.store, "c1"), 2)

    def test_the_fallback_hook_at_epoch_two_delivers_and_a_stale_ack_loses_nothing(self):
        old = self.posttool()["batch"]                                    # offered by the hook at epoch 0
        self.switch("native")
        self.assertEqual((self.posttool(), self.wake(), self.stop(old)),
                         ({"nudge": None}, {"context": None}, {"acked": False}))
        self.switch("hook")                                               # the fallback: epoch 2
        self.assertEqual(self.stop(old), {"acked": False})                # epoch 0's batch: stale, reads nothing
        self.assertEqual(self.unread(), [self.order["id"]])
        fresh = self.posttool()
        self.assertIn("switch now", fresh["nudge"])
        self.assertNotEqual(fresh["batch"], old)
        self.assertEqual(self.wake()["batch"], fresh["batch"])            # the prompt door hears the same pending batch
        self.assertEqual(self.posttool(emitted=fresh["batch"]), {"nudge": None})    # the next call acks it: read, nothing left
        self.assertEqual(self.unread(), [])

    def test_a_subagents_posttool_neither_acks_nor_nudges_and_the_main_threads_next_call_still_acks(self):
        batch = self.posttool()["batch"]
        for agent in ("sub-1", "agent-xyz"):
            self.assertEqual(self.posttool(emitted=batch, agent_id=agent), {"nudge": None})
        self.assertEqual(self.unread(), [self.order["id"]])                  # P37-2 #1: still pending, not acked to a subagent
        self.assertEqual(self.posttool(emitted=batch, agent_id="main"), {"nudge": None})   # 'main' keeps today's ack
        self.assertEqual(self.unread(), [])

    def test_an_absent_or_empty_agent_id_acks_as_before(self):
        batch = self.posttool()["batch"]
        self.assertEqual(self.posttool(emitted=batch, agent_id=""), {"nudge": None})
        self.assertEqual(self.unread(), [])

    def test_a_stop_at_the_new_epoch_acks_the_fresh_batch(self):
        old = self.posttool()["batch"]
        self.switch("native")
        self.switch("hook")
        fresh = self.wake()["batch"]
        self.assertNotEqual(fresh, old)
        self.assertEqual(self.stop(fresh), {"acked": True})
        self.assertEqual(self.unread(), [])

    def test_a_fenced_or_native_chair_hears_nothing_through_any_hook_door(self):
        batch = self.posttool()["batch"]
        silent = ({"nudge": None}, {"context": None}, {"acked": False})
        batches.fence(self.store, self.log, "c1", ARC, "hook")            # fenced for the hook itself: nobody holds it
        self.assertEqual((self.posttool(), self.wake(), self.stop(batch)), silent)
        self.switch("native")
        self.assertEqual((self.posttool(), self.wake(), self.stop(batch)), silent)
        self.assertEqual(self.unread(), [self.order["id"]])

    def codex_turn(self, status="completed"):
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, body="turn",
                  meta=dict(event="turn", chair="c1", turn="T1", status=status))

    def occupancy_pass(self):
        """The Codex settle line of Occupancy.pass_ on a chair that is idle and unpending, with everything else stubbed."""
        occ = mock.MagicMock()
        occ.relay_seated.return_value = False
        occ.ref.side_effect = lambda chair, role="current": None if role == "prev" else mock.Mock(generation=G, session_id=S)
        occ.state.return_value = "idle"
        occ.pending.return_value = False
        occ._codex.return_value = True
        occ._chair.return_value.acquire.return_value = False
        occ.wakeable.return_value = False
        waker = mock.Mock()
        waker.pass_.return_value = None
        with mock.patch("room.occupancy.bridge.occupant_since", return_value=None):
            Occupancy.pass_(occ, "c1", self.store, self.log, ARC, None, waker)

    def test_codex_make_sent_and_progress_work_after_the_hook_epoch_is_above_zero(self):
        self.switch("native")
        self.switch("hook")
        stub = types.SimpleNamespace(_codex=lambda address: True, state=lambda address: "idle")
        got = Occupancy.wake_payload(stub, self.store, self.log, "c1", ARC, SEATED, G, S)
        self.assertEqual(got["ids"], [self.order["id"]])
        Occupancy.wake_sent(self.store, self.log, "c1", ARC, G, S, got["batch_id"], {"turn": "T1"})
        self.occupancy_pass()                                              # the turn has not progressed: nothing read
        self.assertEqual(self.unread(), [self.order["id"]])
        self.codex_turn()
        self.occupancy_pass()
        self.assertEqual(self.unread(), [])
        self.assertEqual([e["meta"]["via"] for e in self.log.since(0) if (e["meta"] or {}).get("event") == "batch_acked"],
                         ["progress"])

    def test_codex_doors_are_closed_while_another_transport_holds_the_chair(self):
        self.switch("appserver")
        stub = types.SimpleNamespace(_codex=lambda address: True, state=lambda address: "idle")
        self.assertIsNone(Occupancy.wake_payload(stub, self.store, self.log, "c1", ARC, SEATED, G, S))
        self.assertEqual(self.unread(), [self.order["id"]])


class Hooks(unittest.TestCase):
    """The emitted stamp (hook_batch) across a turn boundary, REV room:166267."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"ROOM_CHAIR_DIR": self._tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def run_hook(self, hook, event, answer=None):
        """-> (the room posts the hook made, what it printed)."""
        out = io.StringIO()
        with mock.patch.object(hook_batch, "post", return_value=answer or {}) as post, \
                mock.patch("sys.stdin", io.StringIO(json.dumps(event))), mock.patch("sys.stdout", out):
            self.assertEqual(hook.run(), 0)
        return post.call_args_list, out.getvalue()

    def test_a_failed_turns_stamp_never_acks_in_the_next_clean_turn(self):
        hook_batch.stamp("room:7")                      # a batch printed, then the turn failed: no Stop, no PostToolUse
        self.run_hook(hook_prompt, {"prompt": "an unrelated prompt from the owner", "session_id": "S"})
        self.assertIsNone(hook_batch.emitted())
        posts, _ = self.run_hook(hook_stop, {"session_id": "S"})          # the unrelated turn ends cleanly
        self.assertEqual(posts, [])                                        # nothing to ack: the batch re-sends instead

    def test_a_wake_prompt_clears_the_old_stamp_and_stamps_its_own_batch(self):
        hook_batch.stamp("room:7")
        posts, printed = self.run_hook(hook_prompt, {"prompt": "#room: 1 new, below.", "session_id": "S"},
                                       {"context": "ROOM: 1 order waiting", "batch": "room:9"})
        self.assertEqual(len(posts), 1)
        self.assertIn("ROOM: 1 order waiting", printed)
        self.assertEqual(hook_batch.emitted(), "room:9")
        posts, _ = self.run_hook(hook_stop, {"session_id": "S"})
        self.assertEqual(posts[0].args, ("turnend", {"session_id": "S", "emitted": "room:9"}))
        self.assertIsNone(hook_batch.emitted())


if __name__ == "__main__":
    unittest.main()
