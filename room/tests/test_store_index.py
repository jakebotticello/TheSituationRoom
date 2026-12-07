"""The store's event index (oc room:18837; cxc2 room:18806; cc5's profile room:18767): upsert_event files each event
under its kinds, in first-sight order, and bucket()/all_events() serve them, cached until the next upsert.

    python -m unittest room.tests.test_store_index
"""
import pathlib
import tempfile
import threading
import unittest

from room import db
from room.store import Store, keys_of


def ev(eid, **kw):
    return dict({"id": eid, "ts": "2026-09-25T13:00:00Z", "arc": "A", "source": {"type": "room"}}, **kw)


class Index(unittest.TestCase):
    def setUp(self):
        self.s = Store()

    def ids(self, *keys):
        return [e["id"] for e in self.s.bucket(*keys)]

    def test_the_keys(self):
        self.assertEqual(keys_of(ev("room:1", kind="say")), [("mail",)])
        self.assertEqual(keys_of(ev("room:2", kind="system", meta={"event": "delivered"})), [("event", "delivered")])
        self.assertEqual(keys_of(ev("room:3", kind="system")), [])
        self.assertEqual(keys_of({"id": "relay:A/f.md", "arc": "A", "source": {"type": "relay_file"}}), [("relay", "A")])
        self.assertEqual(keys_of(ev("room:4", kind="say", meta={"event": "lifecycle"})), [("event", "lifecycle"), ("mail",)])
        own = ev("room:5", kind="say", **{"from": "cx1", "to": ["cx1"]}, meta={"event": "item", "vendor": "codex", "chair": "cx1"})
        self.assertEqual(keys_of(own), [("event", "item")])                  # a Codex chair's own item is nobody's mail (orch#99)
        self.assertEqual(keys_of(dict(own, meta={"event": "item", "chair": "cx1"})),
                         [("event", "item"), ("mail",), ("mail_to", "A", "cx1")])    # any other shape is mail, as before

    def test_a_conversation_message_is_filed_as_mail_only(self):
        # The Conversation reads the log's conv_index (room/db.py), so the Store files no per-chair conversation key.
        say = lambda eid, frm, to, **kw: ev(eid, kind="say", **{"from": frm, "to": to}, **kw)
        self.assertEqual(keys_of(say("room:1", "jake", ["oc7", "cc1"])),
                         [("mail",), ("mail_to", "A", "oc7"), ("mail_to", "A", "cc1")])
        self.assertEqual(keys_of(say("room:2", "oc7", ["jake"])), [("mail",), ("mail_to", "A", "jake")])
        self.assertEqual(keys_of(say("room:4", "jake", "oc7")), [("mail",), ("mail_to", "A", "oc7")])      # a bare `to`
        self.assertEqual(keys_of({"id": "relay:A/f.md", "arc": "A", "from": "jake", "to": ["oc7"],
                                  "source": {"type": "relay_file"}}), [("relay", "A")])

    def test_first_sight_order_and_a_republish_neither_moves_nor_duplicates(self):
        for i in (1, 2, 3):
            self.s.upsert_event(ev(f"room:{i}", kind="say"))
        self.s.upsert_event(ev("room:1", kind="say", body="edited"))        # a republish, a new seq
        self.assertEqual(self.ids(("mail",)), ["room:1", "room:2", "room:3"])
        self.assertEqual(self.s.bucket(("mail",))[0]["body"], "edited")     # the current event, not the old one
        self.assertEqual(self.ids(("mail",)), [e["id"] for e in self.s.events.values()])

    def test_two_concurrent_upserts_reach_a_subscriber_in_seq_order(self):
        # F3: publish ran after the lock was released, so the thread that took seq 1 could be overtaken by seq 2.
        sub = self.s.subscribe()
        parked, second_done, calls = threading.Event(), threading.Event(), []
        real = self.s.publish

        def spy(name, data):
            first = not calls
            calls.append(data["seq"])
            if first:
                parked.set()
                second_done.wait(0.5)                  # the first publisher stalls here; a lock-held publish keeps seq 2 out
            real(name, data)
            if not first:
                second_done.set()

        self.s.publish = spy
        a = threading.Thread(target=self.s.upsert_event, args=(ev("room:1", kind="say"),))
        a.start()
        self.assertTrue(parked.wait(2))
        b = threading.Thread(target=self.s.upsert_event, args=(ev("room:2", kind="say"),))
        b.start()
        a.join(5)
        b.join(5)
        got = []
        while not sub.empty():
            got.append(sub.get_nowait()[1]["seq"])
        self.assertEqual(got, [1, 2])

    def same_as_a_walk(self, key):
        """A bucket is exactly store.events filtered to that key: the same members, each once, in the same order."""
        want = [e["id"] for e in self.s.all_events() if key in keys_of(e)]
        got = self.ids(key)
        self.assertEqual(got, want, key)
        self.assertEqual(len(got), len(set(got)), key)

    def test_a_meta_event_change_moves_the_id_to_its_new_key_in_first_sight_order(self):
        self.s.upsert_event(ev("room:1", kind="system", meta={"event": "woke"}))
        self.s.upsert_event(ev("room:2", kind="system", meta={"event": "delivered"}))
        self.s.upsert_event(ev("room:1", kind="system", meta={"event": "delivered"}))   # room:1 GAINS delivered
        self.assertEqual((self.ids(("event", "woke")), self.ids(("event", "delivered"))), ([], ["room:1", "room:2"]))
        for key in (("event", "woke"), ("event", "delivered")):
            self.same_as_a_walk(key)

    def test_a_room_to_system_change_and_back(self):
        for i in (1, 2, 3):
            self.s.upsert_event(ev(f"room:{i}", kind="say"))
        self.s.upsert_event(ev("room:2", kind="system"))                             # leaves mail
        self.assertEqual(self.ids(("mail",)), ["room:1", "room:3"])
        self.s.upsert_event(ev("room:2", kind="say"))                                # back: its first-sight slot
        self.assertEqual(self.ids(("mail",)), ["room:1", "room:2", "room:3"])
        self.same_as_a_walk(("mail",))

    def test_a_relay_arc_change(self):
        rel = lambda eid, arc: {"id": eid, "arc": arc, "source": {"type": "relay_file"}}  # noqa: E731
        self.s.upsert_event(rel("relay:1", "A"))
        self.s.upsert_event(rel("relay:2", "B"))
        self.s.upsert_event(rel("relay:1", "B"))
        self.assertEqual((self.ids(("relay", "A")), self.ids(("relay", "B"))), ([], ["relay:1", "relay:2"]))
        for key in (("relay", "A"), ("relay", "B")):
            self.same_as_a_walk(key)

    def test_snapshots_are_immutable(self):
        self.s.upsert_event(ev("room:1", kind="say"))
        self.assertIsInstance(self.s.bucket(("mail",)), tuple)
        self.assertIsInstance(self.s.all_events(), tuple)

    def test_recent_is_the_newest_n_in_first_sight_order_oldest_first(self):
        for i in range(1, 7):
            self.s.upsert_event(ev(f"room:{i}", kind="say"))
        self.s.upsert_event(ev("room:5", kind="say", body="edited"))        # a republish keeps its first-sight place
        whole = tuple(self.s.events.values())
        for n in (0, 3, 6, 10):
            with self.subTest(n):
                self.assertEqual(self.s.recent(n), whole[len(whole) - min(n, len(whole)):])   # the old tail slice, n > 0
        self.assertEqual([e["id"] for e in self.s.recent(3)], ["room:4", "room:5", "room:6"])
        self.assertEqual(self.s.recent(3)[1]["body"], "edited")
        self.assertIsInstance(self.s.recent(3), tuple)

    def test_several_keys_merge_in_first_sight_order(self):
        self.s.upsert_event(ev("room:1", kind="system", meta={"event": "carry_over"}))
        self.s.upsert_event(ev("room:2", kind="say"))
        self.s.upsert_event(ev("room:3", kind="system", meta={"event": "migration_started"}))
        self.s.upsert_event(ev("room:1", kind="system", meta={"event": "carry_over"}))   # a republish: stays first
        self.assertEqual(self.ids(("event", "migration_started"), ("event", "carry_over"), ("mail",)),
                         ["room:1", "room:2", "room:3"])

    def test_cached_until_the_next_upsert_and_a_reader_after_a_write_sees_it(self):
        self.s.upsert_event(ev("room:1", kind="say"))
        a, b = self.s.bucket(("mail",)), self.s.bucket(("mail",))
        self.assertIs(a, b)                                                 # one copy while nothing changes
        self.assertIs(self.s.all_events(), self.s.all_events())
        self.s.upsert_event(ev("room:2", kind="say"))
        self.assertEqual(self.ids(("mail",)), ["room:1", "room:2"])
        self.assertEqual([e["id"] for e in self.s.all_events()], ["room:1", "room:2"])

    def test_key_revision_tracks_republishes_and_both_sides_of_a_move(self):
        mail, relay_a, relay_b = ("mail",), ("relay", "A"), ("relay", "B")
        self.assertEqual(self.s.key_revision(mail, relay_a), 0)
        self.s.upsert_event(ev("room:1", kind="system", meta={"event": "delivered"}))
        self.assertEqual(self.s.key_revision(mail, relay_a), 0)
        self.s.upsert_event(ev("room:2", kind="say"))
        first = self.s.key_revision(mail)
        self.s.upsert_event(ev("room:2", kind="say", body="changed"))
        self.assertGreater(self.s.key_revision(mail), first)
        self.s.upsert_event({"id": "relay:1", "arc": "A", "source": {"type": "relay_file"}})
        before = self.s.key_revision(relay_a)
        self.s.upsert_event({"id": "relay:1", "arc": "B", "source": {"type": "relay_file"}})
        self.assertEqual(self.s.key_revision(relay_a), self.s.key_revision(relay_b))
        self.assertGreater(self.s.key_revision(relay_a), before)

    def test_mail_address_revisions_follow_republish_without_changing_global_mail(self):
        old, new = ("mail_to", "A", "cc1"), ("mail_to", "A", "cc2")
        self.s.upsert_event(ev("room:1", kind="say", to=["cc1"]))
        first = self.s.key_revision(old)
        self.assertEqual(self.s.key_revision(new), 0)
        self.s.upsert_event(ev("room:1", kind="say", to=["cc2"]))
        self.assertGreater(self.s.key_revision(old), first)
        self.assertEqual(self.s.key_revision(old), self.s.key_revision(new))
        self.assertEqual(self.ids(("mail",)), ["room:1"])
        self.assertEqual(self.s.bucket(old, new), ())             # revision-only keys do not copy event buckets

    def test_boot_replay_seeds_it_through_the_same_path(self):
        with tempfile.TemporaryDirectory() as d:
            log = db.Log(pathlib.Path(d) / "room.db")
            try:
                db.record(log, self.s, frm="oc", to=["cc5"], kind="say", arc="A", body="x")
                db.record(log, self.s, frm="room", to=["cc5"], kind="system", arc="A", body="d",
                          meta={"event": "delivered", "chair": "cc5"})
                fresh = Store()
                db.replay(log, fresh)
            finally:
                log.close()
        for key in (("mail",), ("event", "delivered")):
            self.assertEqual([e["id"] for e in fresh.bucket(key)], [e["id"] for e in self.s.bucket(key)])


if __name__ == "__main__":
    unittest.main()
