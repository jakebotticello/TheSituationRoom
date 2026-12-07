"""P37-17 round 2: bridge.UnreadCounts, the roster's per-chair unread count, memoized on the inputs `unread` reads.

The count must always equal len(bridge.unread(...)): a miss on any input recomputes through unread itself, and a hit never
reads the mail. Room-wide mail is the input the Waker's gate token leaves out and a count needs.

    python -m unittest room.tests.test_bridge_unread_counts
"""
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from room import bridge, db, roomconfig
from room.store import Store

ARC = "T_arc"
FLOOR = 1.0


class UnreadCounts(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self._tmp = tempfile.TemporaryDirectory()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.log.close)
        self.cfg(roomconfig.Chair("codex", roles=("OC",), arc=ARC))
        self.now = [1000.0]
        self.counts = bridge.UnreadCounts(clock=lambda: self.now[0])

    def cfg(self, x1):
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": x1, "x2": roomconfig.Chair("codex", arc=ARC)}))
        self.addCleanup(roomconfig.freeze, was)

    def say(self, to, frm="jake", kind="say", arc=ARC, **meta):
        return db.record(self.log, self.store, frm=frm, to=[to], kind=kind, arc=arc, body="m", meta=meta or None)["id"]

    def count(self, chair="x1", since=FLOOR, generation=None):
        return self.counts(self.store, chair, ARC, since, generation)

    def truth(self, chair="x1", since=FLOOR, generation=None):
        return len(bridge.unread(self.store, chair, since, generation))

    def parity(self, chair="x1", **kw):
        got = self.count(chair, **kw)
        self.assertEqual(got, self.truth(chair, **kw))
        return got

    def spy(self):
        return patch.object(bridge, "unread", wraps=bridge.unread)

    # ---- parity: the count is unread's count ---------------------------------------------------------
    def test_the_count_follows_direct_role_and_room_wide_mail_and_their_delivery(self):
        self.assertEqual(self.parity(), 0)
        direct = self.say("x1")
        self.assertEqual(self.parity(), 1)
        room_wide = self.say("room")                               # revw 885554: the Waker token omits this; the count needs it
        self.assertEqual(self.parity(), 2)
        role = self.say("@OC")
        self.assertGreaterEqual(self.parity(), 2)                  # the role mail counts or not as unread decides; the memo must agree
        bridge.deliver(self.store, self.log, "x1", ARC, [room_wide], "inbox")
        self.assertGreaterEqual(self.parity(), 1)
        bridge.deliver(self.store, self.log, "x1", ARC, [direct, role], "inbox")
        self.assertEqual(self.parity(), 0)

    def test_room_wide_mail_arriving_is_counted_at_the_next_tick_and_not_before_it_is_delivered(self):
        self.assertEqual(self.parity(), 0)
        with self.spy() as unread:
            late = self.say("room")
            self.assertEqual(self.parity(), 1)
            calls = unread.call_count
            self.assertEqual(self.count(), 1)                      # a repeat tick: no walk
            self.assertEqual(unread.call_count, calls)
            bridge.deliver(self.store, self.log, "x1", ARC, [late], "inbox")
            self.assertEqual(self.parity(), 0)

    def test_mail_from_the_chair_itself_and_system_lines_are_not_unread(self):
        self.say("x1", frm="x1")
        self.say("x1", frm="room", kind="system")
        self.assertEqual(self.parity(), 0)

    def test_a_new_floor_or_generation_or_config_recomputes(self):
        self.say("x1")
        self.assertEqual(self.parity(), 1)
        with self.spy() as unread:
            self.assertEqual(self.parity(since=10 ** 12), 0)       # a floor past the mail
            self.assertEqual(self.parity(), 1)
            self.assertEqual(self.parity(generation=2), self.truth(generation=2))
            before = unread.call_count
            self.cfg(roomconfig.Chair("codex", roles=("OC", "REV"), arc=ARC))
            self.count()
            self.assertGreater(unread.call_count, before)

    # ---- zero recompute: a hit never reads the mail --------------------------------------------------
    def test_a_repeat_tick_other_chairs_mail_and_unrelated_events_walk_nothing(self):
        self.say("x1")
        self.parity()
        self.parity("x2")
        with self.spy() as unread:
            self.assertEqual(self.count(), 1)
            self.say("x2")                                          # another chair's mail
            self.assertEqual(self.count(), 1)
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="noise", meta={"event": "noise"})
            self.assertEqual(self.count(), 1)
            self.assertEqual(unread.call_count, 0)
        self.assertEqual(self.parity("x2"), 1)

    def test_a_delivery_to_another_chair_does_not_recompute_this_one(self):
        mine = self.say("x1")
        theirs = self.say("x2")
        self.parity()
        self.parity("x2")
        with self.spy() as unread:
            bridge.deliver(self.store, self.log, "x2", ARC, [theirs], "inbox")
            self.assertEqual(self.count(), 1)
            self.assertEqual(unread.call_count, 0)
            self.assertEqual(self.count("x2"), 0)
            self.assertEqual(unread.call_count, 1)                  # x2's own ack moved x2's token
            bridge.deliver(self.store, self.log, "x1", ARC, [mine], "inbox")
            self.assertEqual(self.count(), 0)
            self.assertEqual(unread.call_count, 2)                  # and x1's moved only after x1's own ack
        self.assertEqual((self.parity(), self.parity("x2")), (0, 0))

    # ---- the backstop: the named residual for mail in an arc the token does not watch ----------------
    def test_a_cached_count_is_recounted_once_it_is_backstop_old_even_when_the_token_is_unchanged(self):
        self.say("x1")
        self.assertEqual(self.count(), 1)
        with self.spy() as unread:
            self.now[0] += bridge.UnreadCounts.BACKSTOP_S - 0.1
            self.assertEqual(self.count(), 1)
            self.assertEqual(unread.call_count, 0)                  # still inside the window
            self.now[0] += 0.1                                      # exactly the backstop old
            self.assertEqual(self.count(), 1)
            self.assertEqual(unread.call_count, 1)
            self.assertEqual(self.count(), 1)                       # the recount restarts the window
            self.assertEqual(unread.call_count, 1)

    def test_mail_in_another_arc_or_none_is_counted_after_the_backstop_though_the_token_never_saw_it(self):
        """x2 holds no room-scope role, so its token has no all-mail clause (x1's OC role has one, which already sees every arc)."""
        self.assertEqual(self.count("x2"), 0)
        for arc in ("OTHER_arc", None):
            with self.subTest(arc=arc):
                self.say("x2", arc=arc)
                self.say("room", arc=arc)
                truth = self.truth("x2")
                self.assertGreater(truth, self.count("x2"), "unread counts it, so the token-only memo is behind until the backstop")
                self.now[0] += bridge.UnreadCounts.BACKSTOP_S
                self.assertEqual(self.count("x2"), truth)
                self.assertEqual(self.parity("x2"), truth)
                ids = [e["id"] for e in bridge.unread(self.store, "x2", FLOOR)]
                bridge.deliver(self.store, self.log, "x2", ARC, ids, "inbox")
                self.assertEqual(self.parity("x2"), 0)

    def test_new_mail_to_the_chair_walks_once(self):
        self.parity()
        with self.spy() as unread:
            self.say("x1")
            self.assertEqual(self.count(), 1)
            self.assertEqual(self.count(), 1)
            self.assertEqual(unread.call_count, 1)


if __name__ == "__main__":
    unittest.main()
