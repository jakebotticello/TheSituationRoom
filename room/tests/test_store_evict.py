"""orch#99 / G17 slice 1: the Store lets go of old plumbing events' dicts and loses nothing. The spine keeps every id's seq and
first-sight rank, a registered fold keeps what its readers need, an evicted event reads back from SQLite, and a fold that
raises leaves the Store as it was.

    python -m unittest room.tests.test_store_evict
"""
import json
import pathlib
import random
import tempfile
import unittest
from unittest import mock

from room import batches, clock, codex, db, eviction, handoff_status, projections, receipts, seats, silence
from room import store as store_module
from room.store import MAIL, RELAY_META, Store, StoreError, keys_of, own_output


def delivered_meta(n):
    return {"event": "delivered", "chair": "c1", "via": "inbox", "reader_generation": 1, "migration_id": "m1" if n % 4 == 0 else None,
            "generation": 1, "origins": [f"o{n}"]}


class Evict(unittest.TestCase):
    CAP, HYSTERESIS = 3, 1

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = db.Log(pathlib.Path(self.tmp.name) / "room.db")
        self.addCleanup(self.log.close)                  # runs before the tempdir cleanup: Windows will not delete an open db
        self.store = Store()
        self.store.cold = self.log
        self.state = self.store.register_fold("delivered", ("event", "delivered"), projections._Delivered,
                                              cap=self.CAP, hysteresis=self.HYSTERESIS)

    def record(self, n, store=None):
        """Alternate mail (never evicted) with delivered acks (the evictable kind)."""
        if n % 3:
            return db.record(self.log, store or self.store, frm="room", to=["c1"], kind="system", arc="A", refs=[f"room:{n}"],
                             body=f"ack {n}", meta=delivered_meta(n))
        return db.record(self.log, store or self.store, frm="jake", to=["c1"], kind="say", arc="A", body=f"mail {n}")

    def fill(self, count=24):
        for n in range(1, count + 1):
            self.record(n)

    def control(self):
        """The same log replayed into a Store that registered nothing: every event hot, every fold pulled."""
        control = Store()
        db.replay(self.log, control)
        return control

    def test_events_were_evicted_and_every_walk_still_returns_them_in_order(self):
        self.fill()
        acks = self.store._index[("event", "delivered")]
        self.assertLessEqual(len(acks), self.CAP + self.HYSTERESIS)
        self.assertLess(len(self.store.events), 24)                                    # some dicts are gone
        control = self.control()
        want = [(e["id"], e["seq"], e["body"]) for e in control.events_since(0, limit=1000)]
        got = [(e["id"], e["seq"], e["body"]) for e in self.store.events_since(0, limit=1000)]
        self.assertEqual((got, len(got)), (want, 24))
        self.assertEqual([i for i, _, _ in got], [f"room:{n}" for n in range(1, 25)])

    def test_a_capped_scan_over_evicted_rows_pages_the_same_events_as_the_unbounded_walk(self):
        self.fill()
        want = [e["id"] for e in self.control().events_since(0, q="mail", limit=1000)]
        self.assertLess(len(self.store.events), 24)
        got, since, more = [], 0, True
        while more:
            evs, since, more = self.store.events_scan(since, limit=1000, budget=5, q="mail")
            got += [e["id"] for e in evs]
        self.assertEqual((got, since), (want, 24))
        self.assertEqual(len(want), 8)

    def test_alert_evidence_reads_no_final_response_from_sqlite_and_the_default_still_does(self):
        self.fill()
        db.record(self.log, self.store, frm="oc", to=["c1"], kind="say", arc="A", body="done",
                  meta={"event": "final_response", "chair": "oc", "generation": 1})
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc="A", body="up",
                  meta={"event": "booted", "chair": "oc", "generation": 1})
        names = lambda events: {e["meta"].get("event") for e in events}
        full = names(handoff_status.evidence(self.store, "A"))
        alert = names(handoff_status.evidence(self.store, "A", kinds=handoff_status.ALERT_EVENTS))
        self.assertEqual(({"final_response", "booted"} <= full, "final_response" in alert, "booted" in alert), (True, False, True))

    def test_paging_back_across_the_boundary_repeats_and_skips_nothing(self):
        self.fill()
        control = self.control()
        before, seen = self.store.seq + 1, []
        while True:
            page = self.store.events_before(before, limit=5)
            if not page:
                break
            seen = [e["seq"] for e in page] + seen
            before = page[0]["seq"]
        self.assertEqual(seen, list(range(1, 25)))
        self.assertEqual([e["id"] for e in self.store.events_before(self.store.seq + 1, limit=7, arc="A")],
                         [e["id"] for e in control.events_before(control.seq + 1, limit=7, arc="A")])

    def test_a_windowed_page_equals_the_one_window_page_for_every_filter_and_limit(self):
        self.fill()
        calls = [dict(limit=5), dict(limit=7, arc="A"), dict(limit=50, q="ack 1"), dict(limit=50, q="no such text"),
                 dict(limit=3, kind="say", frm="jake"), dict(limit=0), dict(limit=-1), dict(limit=100)]
        for before in (1, 2, 10, self.store.seq + 1, self.store.seq + 500):
            for kw in calls:
                with self.subTest(before=before, **kw):
                    with mock.patch.object(store_module, "SPINE_WINDOW", 10 ** 9):
                        want = [e["id"] for e in self.store.events_before(before, **kw)]
                    for window in (1, 3, 5, 7):
                        with mock.patch.object(store_module, "SPINE_WINDOW", window):
                            self.assertEqual([e["id"] for e in self.store.events_before(before, **kw)], want, f"window {window}")

    def test_a_search_reaches_an_evicted_event_the_way_a_hot_one_is_reached(self):
        self.fill()
        control = self.control()
        for q in ("ack 1", "mail 6", "ACK 14", "c1", "no such text"):
            with self.subTest(q=q):
                self.assertEqual([e["id"] for e in self.store.events_before(self.store.seq + 1, limit=50, q=q)],
                                 [e["id"] for e in control.events_before(control.seq + 1, limit=50, q=q)])
        self.assertEqual([e["id"] for e in self.store.events_since(0, limit=50, kind="system", frm="room")],
                         [e["id"] for e in control.events_since(0, limit=50, kind="system", frm="room")])

    def test_an_alphanumeric_search_still_finds_an_evicted_event_that_matches_only_through_a_case_fold(self):
        """orch#177: the cold read drops rows that cannot match q; U+212A lowers to "k" in Python and not in SQLite, so that row stays."""
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc="A", refs=["room:1"], body="Kzebra9",
                  meta=delivered_meta(1))
        self.fill()
        self.assertNotIn("room:1", self.store.events)
        control = self.control()
        for q in ("kzebra9", "zebra9", "c1", "ack"):
            with self.subTest(q=q):
                want = [e["id"] for e in control.events_before(control.seq + 1, limit=50, q=q)]
                self.assertEqual([e["id"] for e in self.store.events_before(self.store.seq + 1, limit=50, q=q)], want)
                self.assertEqual(("room:1" in want), q in ("kzebra9", "zebra9", "c1"))

    def test_get_reads_an_evicted_event_back_with_its_seq_and_known_stays_true(self):
        self.fill()
        control = self.control()
        gone = next(f"room:{n}" for n in range(1, 25) if f"room:{n}" not in self.store.events)
        self.assertTrue(self.store.known(gone))
        self.assertFalse(self.store.known("room:999"))
        self.assertEqual(self.store.get(gone), control.events[gone])
        self.assertIsNone(self.store.get("room:999"))
        self.assertEqual(self.store.first_sight(gone), control.first_sight(gone))

    def test_the_fold_holds_exactly_what_a_full_walk_of_every_event_gives(self):
        self.fill()
        control = self.control()
        want = projections.fold(control, "delivered", ("event", "delivered"), projections._Delivered)
        self.assertEqual((self.state.by_chair, self.state.handed), (want.by_chair, want.handed))
        self.assertTrue(self.state.handed)                                              # the migration acks are in it

    def test_the_seats_fold_over_the_hot_rows_equals_the_fold_over_every_row(self):
        from room import seats
        board = lambda op, key, **more: {"event": "board", "key": key, "op": op, "item": {"lede": key}, **more}
        for n in range(1, 25):                                                          # chairs speak in two arcs between the acks
            self.record(n)
            if n % 5 == 0:
                db.record(self.log, self.store, frm="c1", to=["jake"], kind="say", arc="A" if n % 10 else "B", subject=f"on {n}", body="x")
            if n == 6:
                db.record(self.log, self.store, frm="c2", to=["room"], kind="system", arc="A", body="b", meta=board("add", "k1", owner="c2"))
            if n == 12:
                db.record(self.log, self.store, frm="c2", to=["room"], kind="system", arc="A", body="b", meta=board("claim", "k1"))
        self.record(25)                                                                 # a newest room event after the chairs' rows
        control = self.control()
        self.assertLess(len(self.store.all_events()), len(control.all_events()))        # rows really are missing from the hot walk
        for arc in ("A", "B"):
            with self.subTest(arc=arc):
                want = seats._fold_state(control.all_events(), arc)[0]
                self.assertEqual(seats._fold_state(self.store.all_events(), arc)[0], want)
                self.assertEqual(seats._fold_cached(self.store, arc), want)             # the cached path refolds the hot rows to the same

    def test_a_reader_of_an_evicted_key_is_refused_not_answered_short(self):
        self.fill()
        with self.assertRaises(StoreError):
            self.store.bucket(("event", "delivered"))
        with self.assertRaises(StoreError):
            self.store.since_key(("event", "delivered"), None)
        self.assertEqual(len(self.store.bucket(("mail",))), 8)                          # an unevicted key reads as before

    def test_an_evicted_id_cannot_be_upserted_again(self):
        self.fill()
        gone = next(f"room:{n}" for n in range(1, 25) if f"room:{n}" not in self.store.events)
        with self.assertRaises(StoreError):
            self.store.upsert_event({"id": gone, "from": "room", "to": ["c1"], "kind": "system", "meta": {"event": "delivered"}})

    def test_db_publication_treats_an_evicted_published_row_as_published(self):
        self.fill()
        gone = next(n for n in range(1, 25) if f"room:{n}" not in self.store.events)
        ev = self.log.get(gone)
        seq, resynced = self.store.seq, []
        with mock.patch.object(self.store, "resync_all", lambda: resynced.append(1)):
            self.log.pending.add(gone)
            db._publish_pending(self.log, self.store, gone, ev)
        self.assertEqual((self.store.seq, resynced, gone in self.log.pending), (seq, [1], False))   # resynced, not upserted again

    def test_the_guard_keeps_a_relay_row_and_a_read_row_and_any_row_filed_elsewhere(self):
        ack = {"id": "room:5", "source": {"type": "room"}, "meta": {"event": "delivered"}, "kind": "system", "from": "room"}
        key = keys_of(ack)[0]
        self.assertTrue(Store._evictable(ack, key))
        self.assertFalse(Store._evictable(dict(ack, source={"type": "relay_file"}), key))
        self.assertFalse(Store._evictable(dict(ack, read_by=["c1"]), key))
        self.assertFalse(Store._evictable(dict(ack, **{"from": "c1"}), key))               # a chair's row in neither shape
        self.assertFalse(Store._evictable(dict(ack, kind="say"), key))
        self.assertFalse(Store._evictable(dict(ack, meta={"event": "delivered", "relay_files": ["x.md"]}), key))
        self.assertFalse(Store._evictable(dict(ack, id="relay:5"), key))
        self.assertFalse(Store._evictable(dict(ack, meta={"event": "delivered", "huddle": True}), key))     # also in the huddle key

    def test_memory_counts_hot_and_evicted_events_per_key_and_names_no_event(self):
        self.fill()
        hot = len(self.store._index[("event", "delivered")])
        self.assertEqual(self.store.memory(), {"hot_events": len(self.store.events),
                                               "hot_by_key": {"event:delivered": hot, "mail": 8},
                                               "evicted_by_key": {"event:delivered": 16 - hot},     # 16 acks, 8 mail in 24
                                               "eligible_hot": {"event:delivered": hot}})           # every hot ack is evictable

    def test_without_a_cold_reader_nothing_is_evicted(self):
        store = Store()
        store.register_fold("delivered", ("event", "delivered"), projections._Delivered, cap=1, hysteresis=0)
        for n in range(1, 10):
            self.record(n * 3 + 1, store=store)
        self.assertEqual(len(store.bucket(("event", "delivered"))), 9)


def made(chair, method, params, rowid=1, ts="2026-10-22T10:00:00Z", arc="A", subject=""):
    """The event a Codex notification becomes: codex.room_events' kwargs, decoded the way db.replay decodes its row."""
    kw = codex.room_events(chair, method, params, generation=1)[0]
    return db._event((rowid, ts, arc, kw["frm"], json.dumps(kw["to"]), kw["kind"], subject, kw["body"], "[]",
                      json.dumps(kw["meta"])))


def item(chair, n, kind="agentMessage", **more):
    return made(chair, "item/completed", {"item": {"type": kind, "id": f"i{n}", "text": f"t{n}"}, "turnId": f"t{n // 4}"}, n, **more)


def turn(chair, n, status="completed", **more):
    return made(chair, "turn/completed", {"turn": {"id": f"t{n // 4}", "status": status}}, n, **more)


class OwnOutput(unittest.TestCase):
    """orch#99 S2a: a Codex chair's own `item` and `turn` events, in codex.room_events' exact shape, leave the mail and evict;
    any other shape stays as it was."""

    def test_only_the_canonical_shape_is_own_output_and_only_its_item_leaves_the_mail(self):
        it, tn = item("cx1", 1), turn("cx1", 2)
        self.assertEqual((own_output(it), own_output(tn)), (True, True))
        self.assertEqual((keys_of(it), keys_of(tn)), ([("event", "item")], [("event", "turn")]))   # nobody's mail
        for name, other in (("to another", dict(it, to=["cx1", "orch"])), ("from another", {**it, "from": "cx2"}),
                            ("meta.chair another", dict(it, meta=dict(it["meta"], chair="cx2"))),
                            ("not codex", dict(it, meta=dict(it["meta"], vendor="claude"))),
                            ("no vendor", dict(it, meta={k: v for k, v in it["meta"].items() if k != "vendor"})),
                            ("item as system", dict(it, kind="system")), ("turn as say", dict(tn, kind="say")),
                            ("relay row", dict(it, source={"type": "relay_file"})),
                            ("ordinary self-mail", dict(it, meta={"event": "note", "vendor": "codex", "chair": "cx1"}))):
            with self.subTest(name):
                self.assertFalse(own_output(other))
                if other["kind"] != "system" and (other.get("source") or {}).get("type") == "room":
                    self.assertIn(("mail",), keys_of(other))                            # still mail, as before
        self.assertTrue(Store._evictable(it, ("event", "item")))
        self.assertFalse(Store._evictable(dict(it, meta=dict(it["meta"], vendor="claude")), ("event", "item")))

    def test_seats_and_last_activity_read_the_same_from_the_hot_events_as_from_every_event(self):
        """Out-of-order and tied timestamps, blank and whitespace subjects, arc None beside A and B, and a quiet chair whose few
        rows sit trims apart: each (from, arc)'s newest and newest-with-subject stay hot (REV 594596)."""
        store, control, rng = Store(), Store(), random.Random(7)
        store.cold = object()                                                            # a trim needs one; nothing here reads it
        store.register_fold("batches.item", ("event", "item"), batches._Items, cap=3, hysteresis=1)
        store.register_fold("batches.turn", ("event", "turn"), batches._Completed, cap=3, hysteresis=1)
        for n in range(1, 301):
            chair = "cx2" if n in (5, 7, 140) else "cx1"
            more = {"ts": f"2026-10-22T10:{rng.randrange(4):02d}:{rng.randrange(3):02d}Z", "arc": (None, "A", "B")[n % 3]}
            if n % 4 == 0:
                ev = turn(chair, n, "completed" if n % 8 else "failed", **more)
            else:
                ev = item(chair, n, "userMessage" if n % 5 == 0 else "agentMessage",
                          subject=f"s{n}" if n % 7 == 0 else "  " if n % 7 == 1 else "", **more)
            store.upsert_event(ev)
            control.upsert_event(ev)
        self.assertEqual(set(store._evicted_keys), {("event", "item"), ("event", "turn")})
        self.assertLess(len(store.events), 60)
        hot, every = store.all_events(), control.all_events()
        for arc in ("A", "B"):
            with self.subTest(arc=arc):
                want = seats._fold_state(every, arc)[0]
                self.assertEqual(seats._fold_state(hot, arc)[0], want)
                self.assertTrue(want[0].get("cx2") and want[1].get("cx1"))              # the quiet chair and a said subject
                for who in ("cx1", "cx2", {"cx1", "cx2"}):
                    self.assertEqual(silence.last_activity(hot, who, arc), silence.last_activity(every, who, arc))
        self.assertEqual(store.eager("batches.item").turns, projections.fold(control, "i", ("event", "item"), batches._Items).turns)
        self.assertEqual(store.eager("batches.turn").turns,
                         projections.fold(control, "t", ("event", "turn"), batches._Completed).turns)


class MailBase(unittest.TestCase):
    """A Store with a SQLite log and a capped mail fold; no tests of its own."""
    CAP, HYSTERESIS = 3, 1
    AUTHORS = ("c1", "c2", "c3", "c4")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = db.Log(pathlib.Path(self.tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        self.store.cold = self.log
        self.mail = self.store.register_fold("mail", MAIL, projections._Mail, cap=self.CAP, hysteresis=self.HYSTERESIS)

    def say(self, frm="c1", to=("c9",), kind="say", **more):
        return db.record(self.log, self.store, frm=frm, to=list(to), kind=kind, arc="A", body=more.pop("body", "x"), **more)

    def plain(self, count, start=0):
        return [self.say(frm=self.AUTHORS[(start + n) % len(self.AUTHORS)], body=f"m{start + n}") for n in range(count)]


class MailEvict(MailBase):
    """orch#99 S2b: plain mail evicts; the cap counts its evictable rows only, and every protected shape stays hot."""

    def protected(self):
        """One row of every mail shape S2b keeps hot."""
        return {"the owner's words": self.say(frm="jake"), "ask": self.say(kind="ask", to=("jake",), body="- A1: x"),
                "answer": self.say(kind="answer", refs=["room:1"]), "huddle": self.say(meta={"huddle": True}),
                "meta.event": self.say(to=("jake",), meta={"event": "final_response", "auto": True}),
                **{name: self.say(meta={name: value}) for name, value in
                   (("relay_files", ["a.md"]), ("relay_file", "b.md"), ("source_file", "c.md"), ("mirrored", {"d.md": "room:1"}))}}

    def test_protected_rows_neither_trigger_a_trim_nor_count_against_the_cap(self):
        kept = self.protected()
        for n in range(20):
            self.say(kind="ask", to=("jake",), body=f"- A1: {n}")
        self.assertNotIn(MAIL, self.store._evicted_keys)                                # 29 protected rows, no trim
        self.assertEqual(self.store.memory()["eligible_hot"], {"mail": 0})
        made = self.plain(12)
        self.assertIn(MAIL, self.store._evicted_keys)
        self.assertLessEqual(len(self.store._candidates[MAIL]), self.CAP + self.HYSTERESIS + 2 * len(self.AUTHORS))
        for name, ev in kept.items():
            with self.subTest(name):
                self.assertIn(ev["id"], self.store.events)
                self.assertFalse(Store._evictable(ev, MAIL))
        self.assertTrue(Store._evictable(made[-1], MAIL))
        self.assertTrue(any(e["id"] not in self.store.events for e in made))

    def test_a_witness_is_judged_at_each_trim_never_left_out_at_upsert(self):
        quiet = self.say(frm="c9", body="the quiet chair's only row")
        self.assertIn(quiet["id"], self.store._candidates[MAIL])                        # a candidate from the start
        self.plain(12)
        self.assertIn(quiet["id"], self.store.events)                                   # its author's newest: kept
        self.say(frm="c9", body="a newer one")
        self.plain(12, start=12)
        self.assertNotIn(quiet["id"], self.store.events)                                # no longer a witness: evicted
        self.assertEqual(self.store.get(quiet["id"])["body"], "the quiet chair's only row")

    def test_f1_a_capped_key_refuses_since_key_and_f2_a_fold_on_an_evicted_key_refuses_to_seed(self):
        with self.assertRaises(StoreError):
            self.store.since_key(MAIL, None)                                            # before any eviction too
        self.plain(12)
        with self.assertRaises(StoreError):
            self.store.register_fold("late", MAIL, projections._Mail)

    def test_a_hold_pauses_the_trim_until_released_and_is_refused_once_mail_evicted(self):
        self.assertTrue(self.store.hold_eviction(MAIL, "t"))
        self.plain(12)
        self.assertNotIn(MAIL, self.store._evicted_keys)
        self.store.release_eviction(MAIL, "t")
        self.plain(1, start=12)
        self.assertIn(MAIL, self.store._evicted_keys)
        self.assertFalse(self.store.hold_eviction(MAIL, "u"))
        self.assertEqual(self.store._holds[MAIL], set())                                # a refused hold holds nothing
        flag = [True]
        store = Store()
        store.cold = self.log
        store.cap(MAIL, self.CAP, self.HYSTERESIS)
        store.hold_while(MAIL, lambda: flag[0])
        for n in range(12):
            db.record(self.log, store, frm=self.AUTHORS[n % 4], to=["c9"], kind="say", arc="A", body=f"w{n}")
        self.assertNotIn(MAIL, store._evicted_keys)
        flag[0] = False
        db.record(self.log, store, frm="c1", to=["c9"], kind="say", arc="A", body="after")
        self.assertIn(MAIL, store._evicted_keys)

    def test_get_many_and_mail_where_read_evicted_mail_back_only_when_keep_accepts_it(self):
        made = self.plain(12)
        control = Store()
        db.replay(self.log, control)
        gone = [e["id"] for e in made if e["id"] not in self.store.events]
        ids = [e["id"] for e in made] + ["room:999"]
        got = self.store.get_many(ids)
        self.assertEqual(set(got), {e["id"] for e in made})                             # the unknown id is absent
        self.assertEqual({i: got[i] for i in gone}, {i: control.events[i] for i in gone})
        everyone = lambda address, arc: True
        want = [e["id"] for e in projections.mail_where(control, everyone)]
        self.assertEqual([e["id"] for e in projections.mail_where(self.store, everyone)], want)
        asked = []
        hot_only = projections.mail_where(self.store, everyone, keep=lambda *a: asked.append(a) or False)
        self.assertEqual([e["id"] for e in hot_only], [i for i in want if i not in gone])
        self.assertEqual(sorted(eid for _, eid, _ in asked), sorted(gone))             # asked once per evicted row, with its ts
        self.assertTrue(all(when == clock.stamp_epoch(control.events[eid]["ts"]) for _, eid, when in asked))
        self.assertEqual(vars(self.mail)["groups"], vars(projections.fold(control, "lazy", MAIL, projections._Mail))["groups"])


class PairedEvict(MailBase):
    """G98: a mail row that carries a paired meta.event leaves MAIL and its own key together, and is read back from SQLite."""
    FINAL = ("event", "final_response")

    def setUp(self):
        super().setUp()
        self.store.cap(self.FINAL, self.CAP, self.HYSTERESIS, paired=True)

    def final(self, n, frm="c1"):
        return self.say(frm=frm, to=("jake",), body=f"f{n}", meta={"event": "final_response", "auto": True})

    def test_a_paired_row_is_evictable_under_both_keys_and_an_unpaired_event_row_is_not(self):
        ev = self.final(0)
        self.assertTrue(Store._evictable(ev, MAIL, {self.FINAL}))
        self.assertTrue(Store._evictable(ev, self.FINAL, {self.FINAL}))
        self.assertFalse(Store._evictable(ev, MAIL))
        other = self.say(meta={"event": "note"})
        self.assertFalse(Store._evictable(other, MAIL, {self.FINAL}))
        self.assertFalse(Store._evictable(dict(ev, read_by=["c1"]), self.FINAL, {self.FINAL}))
        self.assertFalse(Store._evictable(dict(ev, **{"from": "jake"}), self.FINAL, {self.FINAL}))

    def test_the_final_response_trim_drops_the_row_from_both_buckets_and_reads_it_back(self):
        made = [self.final(n, frm=self.AUTHORS[n % 4]) for n in range(14)]
        gone = [e["id"] for e in made if e["id"] not in self.store.events]
        self.assertTrue(gone)
        for eid in gone:
            self.assertNotIn(eid, self.store._index[MAIL])
            self.assertNotIn(eid, self.store._index[self.FINAL])
            self.assertNotIn(eid, self.store._candidates[MAIL])
        self.assertIn(self.FINAL, self.store._evicted_keys)
        self.assertEqual(self.store.get(gone[0])["body"], "f0")
        self.assertEqual({e["id"] for e in self.log.by_kind("final_response", arc="A")}, {e["id"] for e in made})

    def test_a_mail_hold_pauses_the_paired_trim_too(self):
        self.assertTrue(self.store.hold_eviction(MAIL, "t"))
        for n in range(14):
            self.final(n, frm=self.AUTHORS[n % 4])
        self.assertNotIn(self.FINAL, self.store._evicted_keys)
        self.store.release_eviction(MAIL, "t")
        self.final(14)
        self.assertIn(self.FINAL, self.store._evicted_keys)

    def test_handoff_status_evidence_still_sees_an_evicted_final_response(self):
        made = [self.final(n, frm=self.AUTHORS[n % 4]) for n in range(14)]
        gone = {e["id"] for e in made if e["id"] not in self.store.events}
        self.assertTrue(gone)
        got = {e["id"] for e in handoff_status.evidence(self.store, "A") if e["meta"].get("event") == "final_response"}
        self.assertEqual(got, {e["id"] for e in made})


class MigrationHold(unittest.TestCase):
    """orch#99 S2b: an open migration holds the mail trim, by migration id across chairs, from before the replay."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = db.Log(pathlib.Path(self.tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        patches = (mock.patch.object(eviction, "MAIL_CAP", 3), mock.patch.object(eviction, "MAIL_HYSTERESIS", 1),
                   mock.patch("room.steward.is_steward_room", return_value=False))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def booted(self):
        store = Store()
        eviction.register(store, self.log)
        db.replay(self.log, store)
        eviction.settle(store)
        return store

    def migration(self, store, chair, mid, event="migration_started"):
        db.record(self.log, store, frm="room", to=[chair], kind="system", arc="A", body=f"{chair} {event}",
                  meta={"event": event, "migration_id": mid, "chair": chair})

    def mail(self, store, count, tag):
        for n in range(count):
            db.record(self.log, store, frm=("c1", "c2", "c3")[n % 3], to=["c9"], kind="say", arc="A", body=f"{tag}{n}")

    def test_two_chairs_migrations_hold_until_each_ends_on_its_own_id(self):
        store = self.booted()
        self.migration(store, "a", "m1")
        self.migration(store, "b", "m2")
        self.mail(store, 12, "x")
        self.migration(store, "a", "m1", "carry_over_consumed")
        self.mail(store, 2, "y")
        self.assertNotIn(MAIL, store._evicted_keys)                                     # m2 is still open
        self.migration(store, "b", "m2", "migration_aborted")
        self.mail(store, 1, "z")
        self.assertIn(MAIL, store._evicted_keys)

    def test_a_replay_with_an_open_migration_evicts_no_mail_and_one_that_ended_does(self):
        store = self.booted()
        self.mail(store, 2, "before")
        self.migration(store, "a", "m1")
        self.mail(store, 12, "after")
        self.assertNotIn(MAIL, self.booted()._evicted_keys)                             # the mail before the start is kept too
        self.migration(store, "a", "m1", "carry_over_consumed")
        self.mail(store, 12, "later")
        self.assertIn(MAIL, self.booted()._evicted_keys)


class Poison(projections.Eager):
    """A fold whose prepare raises for one event, to pin that an upsert changes nothing when a fold refuses it."""

    def __init__(self, store):
        self.seen = []

    def prepare(self, e):
        if e.get("body") == "poison":
            raise ValueError("no")
        return lambda: self.seen.append(e["id"])


class FoldFailure(unittest.TestCase):
    def test_a_fold_that_raises_leaves_the_store_the_spine_and_the_other_folds_untouched(self):
        store = Store()
        good = store.register_fold("good", ("event", "x"), Poison)
        store.register_fold("bad", ("event", "x"), Poison)
        store.upsert_event({"id": "room:1", "kind": "system", "from": "room", "meta": {"event": "x"}, "body": "ok"})
        before = (store.seq, dict(store.events), list(store._spine), list(store._seq_of), store.known("room:2"), list(good.seen))
        with self.assertRaises(ValueError):
            store.upsert_event({"id": "room:2", "kind": "system", "from": "room", "meta": {"event": "x"}, "body": "poison"})
        after = (store.seq, dict(store.events), list(store._spine), list(store._seq_of), store.known("room:2"), list(good.seen))
        self.assertEqual(before, after)
        self.assertEqual(store.known("room:2"), False)
        store.upsert_event({"id": "room:2", "kind": "system", "from": "room", "meta": {"event": "x"}, "body": "fine"})
        self.assertEqual((store.seq, good.seen), (2, ["room:1", "room:2"]))

    def test_the_spine_keeps_one_slot_per_upsert_and_tombstones_a_republish(self):
        store = Store()
        store.upsert_event({"id": "room:1", "from": "a", "kind": "say"})
        store.upsert_event({"id": "relay-file-1", "from": "a", "kind": "say", "source": {"type": "relay_file"}})
        store.upsert_event({"id": "relay-file-1", "from": "a", "kind": "say", "source": {"type": "relay_file"}, "read_by": ["b"]})
        self.assertEqual((list(store._spine), store.seq), ([1, 0, -1], 3))
        self.assertEqual([(e["id"], e["seq"]) for e in store.events_since(0)], [("room:1", 1), ("relay-file-1", 3)])
        self.assertEqual((store.first_sight("room:1"), store.first_sight("relay-file-1")), (0, 1))


class ReceiptKeys(unittest.TestCase):
    """prime and the registered fold both trim after every event, as `take` does; they must leave the same keys."""

    def event(self, n, keys):
        return {"id": f"room:{n}", "kind": "system", "from": "room", "source": {"type": "room"},
                "meta": {"event": "usage_receipt", "chair": "c1", "spool": f"s{n}", "rows": [{"key": k} for k in keys]}}

    def test_a_repeat_in_the_same_event_falls_off_with_its_first_place(self):
        log = [self.event(1, ["A"]), self.event(2, ["b", "c", "d"]), self.event(3, ["e", "A"])]
        with mock.patch.object(receipts, "KEYS_KEPT", 4):
            reference = receipts.Receipts(None, Store())
            reference.prime(log)
            store = Store()
            keys = store.register_fold("receipts", ("event", "usage_receipt"), receipts.Keys)
            for e in log:
                store.upsert_event(e)
            self.assertEqual(list(keys.seen), list(reference._seen))
            self.assertEqual(list(keys.seen), [("c1", k) for k in ("b", "c", "d", "e")])    # A repeated before its trim: it kept its place
            store.upsert_event(self.event(4, ["f", "g"]))
            self.assertEqual(list(keys.seen), [("c1", k) for k in ("d", "e", "f", "g")])

    def test_a_repeat_in_a_later_event_is_remembered_again_at_the_end_as_the_live_process_held_it(self):
        """The old oracle (accumulate the whole log, trim once) left b, c, d, e here and forgot A; a live process had already
        trimmed A when the repeat came, and remembers it again."""
        log = [self.event(1, ["A"]), self.event(2, ["b", "c", "d"]), self.event(3, ["e"]), self.event(4, ["A"])]
        with mock.patch.object(receipts, "KEYS_KEPT", 4):
            reference = receipts.Receipts(None, Store())
            reference.prime(log)
            store = Store()
            keys = store.register_fold("receipts", ("event", "usage_receipt"), receipts.Keys)
            for e in log:
                store.upsert_event(e)
            self.assertEqual(list(keys.seen), [("c1", k) for k in ("c", "d", "e", "A")])
            self.assertEqual(list(reference._seen), list(keys.seen))

    def test_know_finds_the_spool_files_still_on_disk_among_every_one_ever_recorded(self):
        store = Store()
        store.register_fold("receipts", ("event", "usage_receipt"), receipts.Keys)
        for n in range(1, 5):
            store.upsert_event(self.event(n, [f"k{n}"]))
        mine = receipts.Receipts(None, store)
        self.assertTrue(mine.registered)
        mine.know((), {("c1", "s2"), ("c1", "s4"), ("c1", "never")})
        self.assertEqual(mine._files, {("c1", "s2"), ("c1", "s4")})


def old_evictable(ev, key, paired=frozenset()):
    """`Store._evictable` as it read before P55-8 stage 0 (git 54e9c996), kept verbatim as the oracle `evict_guard` must equal."""
    if not ((ev.get("source") or {}).get("type") == "room" and not ev.get("read_by")
            and not (ev.get("meta") or {}).get("relay_files") and Store._rowid(ev.get("id")) is not None):
        return False
    own = [k for k in keys_of(ev) if k[0] != "mail_to"]
    if key == MAIL or (key in paired and MAIL in own):
        meta = ev.get("meta") or {}
        if ev.get("from") == "jake" or any(meta.get(k) for k in RELAY_META):
            return False
        if own == [MAIL]:
            return key == MAIL
        return len(own) == 2 and MAIL in own and key in own and next(k for k in own if k != MAIL) in paired
    return ((ev.get("kind") == "system" and ev.get("from") == "room") or own_output(ev)) and keys_of(ev) == [key]


class EvictGuard(unittest.TestCase):
    """P55-8 stage 0: `Store.evict_guard` is the one classifier; `_evictable` is exactly "it names no failing guard"."""
    FINAL = ("event", "final_response")
    WORDS = {"not_room", "read_by", "relay_files", "not_rowid", "jake", "relay_meta", "key_not_mail", "keys_desk", "keys_event",
             "keys_huddle", "keys_other", "shape", "keys"}

    def pool(self):
        """Every combination of the fields the guard reads, plus a Codex chair's own-output item and a paired final_response."""
        metas = [{}, {"event": "delivered"}, {"event": "final_response", "auto": True}, {"event": "page"}, {"huddle": True},
                 {"relay_files": ["a.md"]}, {"relay_file": "b.md"}, {"source_file": "c.md"}, {"mirrored": {"d.md": "room:1"}},
                 {"event": "item", "vendor": "codex", "chair": "cx1"}]
        out = []
        for source in ("room", "relay_file"):
            for kind in ("say", "system", "ask", "answer", "report"):
                for frm in ("room", "jake", "c1", "cx1"):
                    for read_by in ([], ["c1"]):
                        for meta in metas:
                            for eid in ("room:5", "relay:5"):
                                for to in (["c2"], ["jake"], ["cx1"]):
                                    out.append({"id": eid, "source": {"type": source}, "kind": kind, "from": frm, "to": to,
                                                "arc": "A", "read_by": read_by, "meta": meta})
        return out

    def test_the_guard_names_none_exactly_when_the_old_predicate_said_yes_on_every_shape(self):
        seen = {"yes": 0, "no": 0}
        words = set()
        for ev in self.pool():
            for key in {*keys_of(ev), MAIL, self.FINAL, ("event", "nothing"), ("desk",)}:
                for paired in (frozenset(), frozenset((self.FINAL,))):
                    guard, old = Store.evict_guard(ev, key, paired), old_evictable(ev, key, paired)
                    self.assertEqual(guard is None, bool(old), (ev, key, paired, guard))
                    self.assertEqual(Store._evictable(ev, key, paired), bool(old))
                    seen["yes" if old else "no"] += 1
                    if guard is not None:
                        words.add(guard)
        self.assertGreater(seen["yes"], 100)                                           # the equality is not vacuous either way
        self.assertGreater(seen["no"], 1000)
        self.assertEqual(words, self.WORDS)                                            # every word is reachable (keys_other: MAIL asked of a non-mail event)

    def test_the_first_failing_guard_is_named_in_the_order_the_predicate_tests_them(self):
        mail = {"id": "room:5", "source": {"type": "room"}, "kind": "say", "from": "c1", "to": ["c2"], "arc": "A",
                "read_by": [], "meta": {}}
        self.assertIsNone(Store.evict_guard(mail, MAIL))
        cases = {"not_room": dict(mail, source={"type": "relay_file"}, read_by=["c1"]),               # two failures: the first wins
                 "read_by": dict(mail, read_by=["c1"], meta={"relay_files": ["a.md"]}),
                 "relay_files": dict(mail, meta={"relay_files": ["a.md"]}, **{"from": "jake"}),
                 "not_rowid": dict(mail, id="relay:5", **{"from": "jake"}),
                 "jake": dict(mail, meta={"mirrored": {"d.md": "room:1"}}, **{"from": "jake"}),
                 "relay_meta": dict(mail, meta={"source_file": "c.md"}),
                 "keys_desk": dict(mail, kind="ask", to=["jake"]),
                 "keys_event": dict(mail, meta={"event": "page"}),
                 "keys_huddle": dict(mail, meta={"huddle": True})}
        for word, ev in cases.items():
            with self.subTest(word):
                self.assertEqual(Store.evict_guard(ev, MAIL), word)
        self.assertEqual(Store.evict_guard(mail, ("event", "x")), "shape")                 # mail under a capped event key is not a shape
        self.assertEqual(Store.evict_guard(dict(mail, kind="system", **{"from": "room"}), ("event", "x")), "keys")


if __name__ == "__main__":
    unittest.main()
