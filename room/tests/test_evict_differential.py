"""orch#99 / G17 slice 1, the differential gate (orch 586759, REV 586732): one deterministic mixed log of ~20k events, replayed
twice, once with the room's eviction (eviction.register / settle, cap and hysteresis scaled down so every eligible kind really
evicts) and once into a plain Store that evicts nothing. Everything a reader can ask must come back equal: the seven registered
folds (against a lazy fold over the full history), the usage receipts' keys (against Receipts.prime), every event's seq and
first-sight rank, the cold pages forward and back, get(), and the seats' fold over two arcs. Fixture-bound: the log is built from
the producers' schemas, with the legacy shapes they emitted (no reader_generation, no migration id, no inj, no spool, no arc).
It reads no room state.

    python -m unittest room.tests.test_evict_differential
"""
import itertools
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import bridge, codex, config, db, drift, eviction, guests, pager, projections, receipts, roomconfig, seats
from room.store import MAIL, Store, keys_of, own_output

N, CAP, HYSTERESIS, KEYS = 20000, 40, 20, 150
MAIL_CAP, MAIL_HYSTERESIS = 200, 50
PAIRED = frozenset(("event", e) for e in eviction.CAPPED_MAIL)     # G98: mail rows of these kinds evict from both buckets
CHAIRS = ("c1", "c2", "c3", "c4", "c5", "c6")
CODEX = ("cx1", "cx2")
GUEST = "g1"
KINDS = ("delivered", "woke", "inject", "inject_done", "batch", "batch_acked", "batch_sent", "usage_receipt",
         "item", "turn", "approval", "ran", "approval_pending", "mediated", "booted")


def plumbing(n, chair, arc):
    """The plumbing event(s) of step n: (kind meta, refs) in the shapes the producers write; every 7th is the legacy shape."""
    legacy = n % 7 == 0
    refs = [f"room:{max(1, n - 3)}"]
    if n % 8 == 0:
        meta = {"event": "delivered", "chair": chair, "via": "inbox" if n % 16 else "hook"}
        if not legacy:
            meta["reader_generation"] = 1 + n % 3
        if n % 11 == 0:
            meta.update(migration_id=f"m{n % 5}", origins=[f"o{n}"], generation=1 + n % 3)
        return meta, refs
    if n % 8 == 1:
        return {"event": "woke", "chair": chair, **({} if legacy else {"inj": f"room:{n - 1}"})}, refs
    if n % 8 == 2:
        return {"event": "inject", "key": f"k{n}", "chair": chair, "session_id": f"s{n % 9}", "absorbed": False,
                "sha256": f"{n:064x}"}, []
    if n % 8 == 3:
        return {"event": "inject_done", "inj": f"room:{n - 1}", "outcome": "ok" if n % 5 else "error"}, []
    if n % 8 == 4:
        return {"event": "batch", "chair": chair, "generation": 1, "session": f"s{n % 9}", "ids": refs, "more": 0,
                "body_sha256": f"{n:064x}", **({} if legacy else {"transport": "native", "epoch": n % 4})}, refs
    if n % 8 == 5:
        return {"event": "batch_acked", "chair": chair, "batch_id": f"room:{n - 1}", "via": "native"}, refs
    if n % 8 == 6:
        return {"event": "batch_sent", "chair": chair, "batch_id": f"room:{n - 2}", "turn": n}, []
    rows = [{"key": f"r{(n * 7 + i) % 400}"} for i in range(3)]               # keys repeat late, as a retried receipt does
    return {"event": "usage_receipt", "chair": chair, "generation": 1, "rows": rows,
            **({} if legacy else {"spool": f"sp{n % 50}"})}, []


def codex_rows(n):
    """A Codex chair's own output at step n, made by codex.room_events itself: cx1 busy, cx2 quiet (a row every 1,500 steps)."""
    out = []
    if n % 2 == 0 or n % 1500 == 7:
        chair, kind = "cx2" if n % 1500 == 7 else "cx1", "userMessage" if n % 10 == 0 else "agentMessage"
        out += codex.room_events(chair, "item/completed",
                                 {"item": {"type": kind, "id": f"i{n}", "text": f"t{n}"}, "turnId": f"t{n // 6}"}, 1)
    if n % 6 == 3:
        out += codex.room_events("cx1", "turn/completed",
                                 {"turn": {"id": f"t{n // 6}", "status": "completed" if n % 12 == 3 else "failed"}}, 1)
    if n % 14 == 5 or n % 1500 == 11:                                         # the quiet chair's newest row can be one of these
        out += codex.room_events("cx2" if n % 1500 == 11 else "cx1", codex.MEDIATED,
                                 {"kind": "shell", "decision": "accept", "targets": [f"cmd {n}"], "rungs": ["L1"],
                                  "itemId": f"i{n}", "turnId": f"t{n // 6}"}, 1)
    return out


def approve_rows(n, chair):
    """approve.py's `approval` and `ran` rows (approve.py:286, :792), and approval_overrule.record's `approval_pending`."""
    out = []
    if n % 10 == 6:
        out.append({"body": "Bash: permission deny; complete call available privately.", "meta": {
            "event": "approval_pending", "room_id": "r", "chair": chair, "generation": 1, "session": "s1", "vendor": "claude",
            "workspace": "w", "class": "read", "rule": "r", "call_sha256": f"{n:064x}"}})
    if n % 5 == 1:
        out.append({"body": f"Bash: allow at L1. {n}", "meta": {
            "event": "approval", "chair": chair, "generation": 1, "session_id": "s1", "tool": "Bash", "rung": "L1",
            "decision": "allow", "class": "read", "rule": "r", "tool_use_id": f"u{n}", "permission_mode": "default"}})
    if n % 10 == 2:
        out.append({"body": "Bash ran after allow at L2", "meta": {
            "event": "ran", "chair": chair, "tool": "Bash", "rung": "L2", "decision": "allow", "tool_use_id": f"u{n}"}})
    return out


def mail_rows(tx, n, chair, arc, replies):
    """orch#99 S2b's mail: chair-to-chair, role, room, alias and guest mail (the evictable shape), each protected shape beside
    it, and the pager's pages to the Desk with their replies long after (every third page unanswered)."""
    other = CHAIRS[(n + 2) % len(CHAIRS)]
    if n % 4 == 1:
        tx.event(frm=chair, to=[other], kind="say" if n % 8 == 1 else "report", arc=arc, body=f"to {other} {n}")
    if n % 10 == 3:
        tx.event(frm=chair, to=["@ENG"], kind="say", arc=arc, body=f"role {n}")
    if n % 15 == 4:
        tx.event(frm=chair, to=["room"], kind="say", arc=arc, body=f"all {n}")
    if n % 33 == 7:
        tx.event(frm=chair, to=[f"{other}@{config.ROOM_TAG}"], kind="say", arc=arc, body=f"alias {n}")
    if n % 25 == 5:
        tx.event(frm=chair, to=[GUEST], kind="say", arc="A", body=f"guest {n}")
    if n % 97 == 0:
        tx.event(frm=chair, to=[other], kind="say", arc=arc, body=f"mirrored {n}", meta={"relay_files": [f"f{n}.md"]})
        tx.event(frm=chair, to=["jake"], kind="ask", arc=arc, body=f"- A1: ask {n}")
        tx.event(frm=chair, to=["jake"], kind="say", arc=arc, body=f"final {n}", meta={"event": "final_response", "auto": True})
    if n % 400 == 10:
        page = tx.event(frm="room", to=["c2"], kind="say", arc="A", body=f"page {n}",
                        meta={"event": "page", pager.MARK: True, "incident": f"i{n}"})
        if n % 1200 != 10:
            replies[n + 300] = page["id"]
    if n in replies:
        tx.event(frm="c3", to=["room"], kind="say", arc="A", body="not the page's recipient", refs=[replies[n]])
        tx.event(frm="c2", to=["room"], kind="say", arc="A", body="sent", refs=[replies[n]])


def build(log):
    """~N steps in one transaction: plumbing every step, and between them mail, chair says, board ops, a Codex chair's own
    output and approvals, in two arcs and none."""
    board = lambda op, key, **more: {"event": "board", "key": key, "op": op, "item": {"lede": key}, **more}
    replies = {}

    def work(tx):
        for n in range(1, N + 1):
            chair, arc = CHAIRS[n % len(CHAIRS)], "A" if n % 3 else "B"
            meta, refs = plumbing(n, chair, arc)
            tx.event(frm="room", to=[chair], kind="system", arc=None if n % 13 == 0 else arc, refs=refs, body=f"{meta['event']} {n}", meta=meta)
            for kw in codex_rows(n):
                tx.event(arc=("A", "B", None)[n % 3], **kw)
            for kw in approve_rows(n, chair):
                tx.event(frm="room", to=[chair], kind="system", arc=arc, **kw)
            if n % 40 == 20:                                                # occupancy.boot_ack's event; a generation recurs
                tx.event(frm="room", to=["room"], kind="system", arc=arc, body=f"booted {n}",
                         meta={"event": "booted", "chair": chair, "generation": 1 + n // 4000, "ack": f"room:{n}"})
            if n % 50 == 0:
                tx.event(frm="jake", to=["cx1"], kind="say", arc="A", body=f"cx mail {n}")
            if n % 700 == 0:                                                # an ordinary note to itself: mail, never own output
                tx.event(frm="cx1", to=["cx1"], kind="say", arc="A", body=f"note {n}", meta={"event": "note", "chair": "cx1"})
            if n % 6 == 0:
                tx.event(frm="jake", to=[chair], kind="say", arc=arc, body=f"mail {n}")
            says, boards = "A" if (n // 9) % 2 else "B", "A" if (n // 500) % 2 else "B"      # both arcs get chair says and a board
            if n % 9 == 0:
                tx.event(frm=chair, to=["jake"], kind="say", arc=says, subject=f"working on {n}", body="x")
            if n % 500 == 0:
                tx.event(frm=chair, to=["room"], kind="system", arc=boards, body="b", meta=board("add", f"b{n}", owner=chair))
            if n % 500 == 250:
                tx.event(frm=chair, to=["room"], kind="system", arc=boards, body="b", meta=board("claim", f"b{n - 250}"))
            mail_rows(tx, n, chair, arc, replies)
    log.transact(work)


class OldTrim(Store):
    """The plumbing trim and guard as they were before S2b (store.py at 91a4c60): the whole bucket counted, the shape
    re-judged in the walk. It never trims mail, which it could not evict."""

    @staticmethod
    def _evictable(ev, key, paired=()):
        return ((ev.get("source") or {}).get("type") == "room"
                and ((ev.get("kind") == "system" and ev.get("from") == "room") or own_output(ev))
                and not ev.get("read_by") and not (ev.get("meta") or {}).get("relay_files")
                and Store._rowid(ev.get("id")) is not None and keys_of(ev) == [key])

    def _trim(self, key):
        cap, hysteresis = self._evict[key]
        bucket = self._index.get(key)
        if key == MAIL or self.cold is None or bucket is None or len(bucket) <= cap + hysteresis:
            return
        kept, dropped = self._witnesses(bucket), 0
        for eid in list(itertools.islice(bucket, len(bucket) - cap)):
            ev = self.events.get(eid)
            if ev is not None and eid not in kept and self._evictable(ev, key):
                del self.events[eid]
                del bucket[eid]
                dropped += 1
        if dropped:
            self._evicted_keys[key] = self._evicted_keys.get(key, 0) + dropped
            self.version += 1


def pages(store, forward):
    got, cursor = [], 0 if forward else store.seq + 1
    while True:
        page = store.events_since(cursor, limit=700) if forward else store.events_before(cursor, limit=700)
        if not page:
            return got
        got = got + [(e["id"], e["seq"]) for e in page] if forward else [(e["id"], e["seq"]) for e in page] + got
        cursor = page[-1]["seq"] if forward else page[0]["seq"]


class Differential(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.log = db.Log(pathlib.Path(cls.tmp.name) / "room.db")
        build(cls.log)
        with mock.patch.object(eviction, "CAP", CAP), mock.patch.object(eviction, "HYSTERESIS", HYSTERESIS), \
                mock.patch.object(eviction, "MAIL_CAP", MAIL_CAP), mock.patch.object(eviction, "MAIL_HYSTERESIS", MAIL_HYSTERESIS), \
                mock.patch.object(receipts, "KEYS_KEPT", KEYS), mock.patch("room.steward.is_steward_room", return_value=False):
            cls.store = Store()
            eviction.register(cls.store, cls.log)
            db.replay(cls.log, cls.store)
            eviction.settle(cls.store)
            cls.old = OldTrim()
            eviction.register(cls.old, cls.log)
            db.replay(cls.log, cls.old)
            eviction.settle(cls.old)
            cls.control = Store()
            db.replay(cls.log, cls.control)
            cls.reference = receipts.Receipts(None, Store())
            cls.reference.prime(cls.control.bucket(("event", receipts.EVENT)))
        with mock.patch("room.store.own_output", return_value=False):
            cls.premail = Store()                                       # the index before S2a: a Codex chair's items are mail
            db.replay(cls.log, cls.premail)
        cfg = roomconfig.RoomConfig(chairs={c: roomconfig.Chair("codex" if c in CODEX else "claude", roles=("ENG",), arc="A")
                                            for c in CHAIRS + CODEX})
        cls.addClassCleanup(roomconfig.freeze, roomconfig.freeze(cfg))

    @classmethod
    def tearDownClass(cls):
        cls.log.close()
        cls.tmp.cleanup()

    def test_every_eligible_kind_really_evicted_and_nothing_else_did(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                key = ("event", kind)
                self.assertIn(key, self.store._evicted_keys)
                self.assertLessEqual(len(self.store._index[key]), CAP + HYSTERESIS)
                self.assertGreater(len(self.control.bucket(key)), CAP + HYSTERESIS)
        self.assertEqual(self.store.seq, self.control.seq)
        gone = [e for e in self.control.all_events() if e["id"] not in self.store.events]
        self.assertGreater(len(gone), N // 2)                                           # plumbing is most of this log, as in the room's
        for e in gone:
            if MAIL in keys_of(e):                                                      # S2b: only plain mail
                self.assertTrue(Store._evictable(e, MAIL, PAIRED), e["id"])
                continue
            self.assertIn((e["meta"] or {}).get("event"), KINDS)
            self.assertTrue((e["from"], e["kind"]) == ("room", "system") or own_output(e) or e["meta"]["event"] == "mediated", e["id"])
        self.assertTrue(any(e["from"] == "cx2" for e in gone))                          # the quiet chair lost rows across trims
        notes = [e for e in self.control.bucket(("mail",)) if e["from"] == "cx1" and e["to"] == ["cx1"]]
        self.assertTrue(notes and all(e["id"] in self.store.events for e in notes))     # its ordinary note to itself stays mail, hot

    def test_the_mail_readers_answer_as_they_did_when_a_codex_chairs_items_were_mail(self):
        mail = {e["id"] for e in self.control.bucket(("mail",))}                       # the index, which eviction does not change
        left = [e for e in self.premail.bucket(("mail",)) if e["id"] not in mail]
        self.assertTrue(left)
        self.assertTrue(all(own_output(e) for e in left))                               # only the canonical items left the mail
        seated = 1.0                                                                    # a mail floor before every row (0 is "not seated")
        for chair in CHAIRS + CODEX:
            with self.subTest(chair=chair):
                want = [e["id"] for e in bridge.unread(self.premail, chair, seated)]
                self.assertEqual([e["id"] for e in bridge.unread(self.store, chair, seated)], want)
                self.assertEqual([e["id"] for e in bridge.unread(self.store, chair, seated, waiting=True)],
                                 [e["id"] for e in bridge.unread(self.premail, chair, seated, waiting=True)])
                if chair in ("c1", "cx1"):                                              # build() mails these two (n % 6 == 0 is c1)
                    self.assertTrue(want)                                               # mail is waiting: the equality is not vacuous
        replies = lambda s: [e["id"] for e in s.bucket(("mail",)) if e.get("refs") and e.get("kind") in ("say", "report")]
        incidents = lambda s: [e["id"] for e in s.bucket(("mail",)) if pager.is_incident(e)]
        self.assertEqual((replies(self.control), incidents(self.control)), (replies(self.premail), incidents(self.premail)))

    # ---- orch#99 S2b: mail ------------------------------------------------------------------------------------------
    def test_mail_really_evicted_and_every_protected_shape_stayed_hot(self):
        self.assertIn(MAIL, self.store._evicted_keys)
        self.assertLessEqual(len(self.store._candidates[MAIL]), MAIL_CAP + MAIL_HYSTERESIS + 2 * 3 * len(CHAIRS + CODEX))
        protected = [e for e in self.control.bucket(MAIL) if not Store._evictable(e, MAIL, PAIRED)]
        finals = [e for e in self.control.bucket(MAIL) if (e.get("meta") or {}).get("event") == "final_response"]
        self.assertTrue(finals and any(e["id"] not in self.store.events for e in finals))      # G98: the paired kind really leaves
        self.assertFalse(any(e in protected for e in finals))
        shapes = {"jake": lambda e: e["from"] == "jake", "ask": lambda e: e["kind"] == "ask",
                  "page": lambda e: (e.get("meta") or {}).get("event") == "page",
                  "relay_files": lambda e: (e.get("meta") or {}).get("relay_files")}
        for name, test in shapes.items():
            with self.subTest(name):
                rows = [e for e in protected if test(e)]
                self.assertTrue(rows)
                self.assertTrue(all(e["id"] in self.store.events for e in rows))
        self.assertTrue(all(e["id"] in self.store.events for e in protected))

    def test_the_mail_fold_equals_a_lazy_fold_over_the_full_history(self):
        got, want = self.store.eager("mail"), projections.fold(self.control, "lazy.mail", MAIL, projections._Mail)
        for field in ("groups", "sources", "answered", "names"):
            self.assertEqual(getattr(got, field), getattr(want, field), field)
        self.assertTrue(want.groups and want.names)

    def floors(self):
        """Mail floors before every row, mid-log, and a Floor that names a vacate in its own second."""
        every = self.control.all_events()
        mid = every[len(every) // 2]
        same = bridge.Floor(bridge.epoch_of(mid))
        same.after = bridge._num(mid)
        return {"before all": 1.0, "mid": bridge.epoch_of(mid), "same second": same}

    def test_unread_settle_and_close_directed_read_evicted_mail_as_the_all_hot_control_does(self):
        cold = False
        for chair in CHAIRS:
            for label, since in self.floors().items():
                with self.subTest(chair=chair, floor=label):
                    want = [e["id"] for e in bridge.unread(self.control, chair, since)]
                    self.assertEqual([e["id"] for e in bridge.unread(self.store, chair, since)], want)
                    self.assertEqual(bridge._stale(self.store, chair, since), bridge._stale(self.control, chair, since))
                    cold = cold or any(i not in self.store.events for i in want)
            with self.subTest(chair=chair, floor="NO_CUTOFF"):                          # close_directed's read, aliases included
                names = {chair, *roomconfig.address_names(chair)}
                directed = lambda s: [e["id"] for e in bridge.unread(s, chair, bridge.NO_CUTOFF) if names.intersection(e.get("to") or ())]
                self.assertEqual(directed(self.store), directed(self.control))
        self.assertTrue(cold)                                                           # evicted mail really was served
        self.assertTrue(any("@" in t and not t.startswith("@") for chair in CHAIRS          # alias mail is in some chair's window
                            for e in bridge.unread(self.control, chair, bridge.NO_CUTOFF) for t in e.get("to") or ()))

    def test_a_guests_unread_reads_evicted_mail_as_the_all_hot_control_does(self):
        reader = lambda s: [e["id"] for e in guests.Guests.unread(
            types.SimpleNamespace(store=s, _rows=lambda: {GUEST: {"epoch": 1.0}}), GUEST)]
        want = reader(self.control)
        self.assertEqual(reader(self.store), want)
        self.assertTrue(any(i not in self.store.events for i in want))

    def test_the_pagers_reply_walk_finds_each_pages_first_reply_though_it_was_evicted(self):
        waiting = lambda s: {p["id"]: p for p in s.bucket(("event", "page"))}
        replies = lambda s: {pid: e["id"] for pid, e in pager.Pager._replies(types.SimpleNamespace(store=s), waiting(s)).items()}
        want = replies(self.control)
        self.assertEqual(replies(self.store), want)
        self.assertTrue(want and len(want) < len(waiting(self.control)))                # every third page has no reply
        self.assertTrue(any(i not in self.store.events for i in want.values()))
        self.assertTrue(all(self.control.events[i]["from"] == "c2" for i in want.values()))

    def test_twins_and_a_drift_source_read_the_same_with_mail_evicted(self):
        names = [f"f{n}.md" for n in range(97, N + 1, 97)]
        self.assertEqual([projections.twins(self.store).get(n) for n in names],
                         [projections.twins(self.control).get(n) for n in names])
        gone = [e["id"] for e in self.control.bucket(MAIL) if e["id"] not in self.store.events][:5]
        self.assertEqual(drift.sources(self.store, gone, None), drift.sources(self.control, gone, None))
        self.assertTrue(all(drift.sources(self.store, gone, None).values()))

    def test_the_plumbing_kinds_evict_exactly_as_before_s2b(self):
        for kind in (k for k in KINDS if k != "mediated"):                  # the old guard kept a chair's own system row
            with self.subTest(kind=kind):
                key = ("event", kind)
                self.assertEqual(list(self.store._index[key]), list(self.old._index[key]))
                self.assertEqual(self.store._evicted_keys.get(key), self.old._evicted_keys.get(key))

    def test_each_plan_fold_equals_a_lazy_fold_over_the_full_history(self):
        for name, event, make in eviction.PLAN:
            with self.subTest(fold=name):
                key = ("event", event)
                want = vars(projections.fold(self.control, "lazy." + name, key, make))
                self.assertEqual(vars(self.store.eager(name)), want)
                self.assertTrue(any(want.values()))                                     # the fold is not trivially empty

    def test_the_receipt_keys_equal_what_prime_leaves_after_boot(self):
        keys = self.store.eager("receipts")
        self.assertEqual(list(keys.seen), list(self.reference._seen))
        self.assertEqual(len(keys.seen), KEYS)                                          # the trim really fired
        every = {(e["meta"]["chair"], e["meta"]["spool"]) for e in self.control.bucket(("event", receipts.EVENT))
                 if e["meta"].get("spool") is not None}
        self.assertEqual(keys.spools, every)

    def test_seq_rank_and_cold_pages_match_the_control_both_ways(self):
        want = pages(self.control, True)
        self.assertEqual(len(want), self.control.seq)                                   # no page cap hid a row
        self.assertEqual(pages(self.store, True), want)
        self.assertEqual(pages(self.store, False), want)
        self.assertEqual(pages(self.control, False), want)
        for e in self.control.all_events()[:: len(want) // 400]:
            self.assertEqual(self.store.first_sight(e["id"]), self.control.first_sight(e["id"]))
            self.assertEqual(self.store.get(e["id"]), e)
            self.assertTrue(self.store.known(e["id"]))

    def test_the_seats_fold_over_two_arcs_renders_what_the_full_fold_renders(self):
        self.assertLess(len(self.store.all_events()), len(self.control.all_events()))
        for arc in ("A", "B"):
            with self.subTest(arc=arc):
                got, full = seats._fold_state(self.store.all_events(), arc)[0], seats._fold_state(self.control.all_events(), arc)[0]
                self.assertEqual(got[1:], full[1:])                                     # said, relay_from, items, tasks
                self.assertEqual({k: v for k, v in got[0].items() if k != "room"}, {k: v for k, v in full[0].items() if k != "room"})
                self.assertEqual(seats._fold_cached(self.store, arc), got)
                self.assertTrue(full[3] and full[1] and full[4])                        # board items, chair says and tasks, in EACH arc


if __name__ == "__main__":
    unittest.main()
