"""The incremental projections (oc#175, REV 265971/266674): the Store's append-delta primitive and the bridge and batch
projections built on it answer exactly what the full-history scans they replaced did, after every kind of change. The scans
are kept here, verbatim from before the change, as the oracles.

    python -m unittest room.tests.test_projections
"""
import bisect
import pathlib
import tempfile
import unittest
from unittest import mock

from room import batches, bridge, clock, db, foldcodec, projections, prompts, roomconfig
from room.store import Store

ARC = "T_arc"
SEATED = 1.0
NATIVE = "native"


def ev(eid, **kw):
    return dict({"id": eid, "ts": "2026-09-25T13:00:00Z", "arc": ARC, "source": {"type": "room"}}, **kw)


# ------------------------------------------------------------------ the oracles: the walks the projections replaced
def m(e):
    return (e or {}).get("meta") or {}


def scan_delivered(store, chair, vias=None, generation=None):
    out = set()
    for e in store.bucket(("event", "delivered")):
        mm = e.get("meta") or {}
        if (e.get("kind") == "system" and mm.get("chair") == chair and (vias is None or mm.get("via") in vias)
                and (generation is None or mm.get("reader_generation") in (None, generation))):
            out.update(e.get("refs") or [])
    return out


def scan_unconfirmed(store, chair):
    read = {}
    for e in store.bucket(("event", "delivered")):
        if e.get("kind") == "system" and m(e).get("via") in bridge.READ_VIAS:
            read.setdefault(m(e).get("chair"), set()).update(e.get("refs") or [])
    pending = {}
    for e in store.bucket(("event", "batch_settled")):
        ids = pending.setdefault(m(e).get("chair"), {})
        for i in m(e).get("ids") or []:
            if i not in read.get(m(e).get("chair"), ()):
                ids.setdefault(i, m(e).get("sent_at"))
    return pending.get(chair, {})


def scan_unread(store, chair, since, generation=None, waiting=False):
    done = scan_delivered(store, chair, bridge.READ_VIAS, generation)
    carry = bridge._applies(bridge.carry_of(store, chair), generation)
    owned = (carry["ids"] | carry["late"]) if carry else set()
    twins = bridge._twins(bridge._twin_events(store)) if carry else {}
    named, names = bridge.named_since(store, chair, since), roomconfig.address_names(chair)
    evs = [e for e in store.bucket(("mail",))
           if e.get("from") != chair and e["id"] not in done
           and (bridge._addressed_to(e, chair, names) or "room" in (e.get("to") or []))
           and not bridge.delivered_elsewhere(e)
           and (bridge.is_mail_for(e, chair, since, named) or (carry and bridge.logical_origin(e, twins=twins) in owned))]
    acks = {e["id"] for e in evs if e.get("to") == ["room"] and (e.get("body") or "").strip().startswith("booted ")}
    if acks:
        hidden = acks & {m(e).get("ack") for e in store.bucket(("event", "booted")) if bridge._is_room(e)}
        evs = [e for e in evs if e["id"] not in hidden]
    if waiting:
        held = scan_unconfirmed(store, chair)
        evs = [e for e in evs if e["id"] not in held]
    return sorted(evs, key=lambda e: (e.get("kind") not in bridge.FIRST_KINDS, e.get("seq") or 0))


def scan_closed(store):
    return {m(a).get("batch_id") for k in ("batch_acked", "batch_settled", "batch_released")
            for a in store.bucket(("event", k))}


def scan_open(store, chair, generation, session):
    for e in reversed(store.bucket(("event", "batch"))):
        if m(e).get("chair") != chair:
            continue
        if (m(e).get("generation"), m(e).get("session")) != (generation, session):
            return None
        return None if e["id"] in scan_closed(store) else e
    return None


def scan_newest(store, chair):
    return next((m(e) for e in reversed(store.bucket(("event", "transport_epoch"))) if m(e).get("chair") == chair), None)


def scan_claim_of(store, batch_id):
    return next((e for e in store.bucket(("event", "batch_claim")) if m(e).get("batch_id") == batch_id), None)


def scan_turn_of(store, claim_id):
    return next((m(b).get("turn_id") for b in store.bucket(("event", "batch_bound")) if m(b).get("claim_id") == claim_id), None)


def scan_stage(store, held):
    stages = {m(r).get("stage") for r in store.bucket(("event", "batch_receipt")) if m(r).get("batch_id") == held["id"]}
    return ("ambiguous" if "ambiguous" in stages else "accepted" if "accepted" in stages
            else "claimed" if scan_claim_of(store, held["id"]) else "offered")


def scan_unresolved(store, chair):
    closed, batches_by_id, out = scan_closed(store), {e["id"]: e for e in store.bucket(("event", "batch"))}, []
    for c in store.bucket(("event", "batch_claim")):
        if m(c).get("chair") != chair or m(c)["batch_id"] in closed:
            continue
        stage = scan_stage(store, batches_by_id[m(c)["batch_id"]])
        out.append({"batch_id": m(c)["batch_id"], "claim_id": c["id"], "stage": "needs_resolve" if stage == "ambiguous" else stage,
                    "bound": scan_turn_of(store, c["id"]) is not None,
                    "ids": m(batches_by_id[m(c)["batch_id"]]).get("ids") or []})
    return out


def scan_alive(store, chair, turn):
    return any(m(e).get("chair") == chair and m(e).get("turn") == turn and m(e).get("item") != "userMessage"
               for e in store.bucket(("event", "item"))) or any(
        m(e).get("chair") == chair and m(e).get("turn") == turn and m(e).get("status") == "completed"
        for e in store.bucket(("event", "turn")))


def scan_sources(store, chair):
    return {m(e).get("source_file") for e in store.bucket(("mail",)) if chair in (e.get("to") or [])} - {None}


# ------------------------------------------------------------------ the Store primitive
class SinceKey(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        self.key = ("event", "delivered")

    def add(self, eid, **kw):
        self.s.upsert_event(ev(eid, kind="system", meta={"event": "delivered"}, **kw))

    def ids(self, got):
        return [e["id"] for e in got[1]]

    def test_an_append_hands_back_only_the_tail_and_a_quiet_key_hands_back_nothing(self):
        self.add("room:1")
        first = self.s.since_key(self.key, None)
        self.assertEqual((first[0], self.ids(first)), (True, ["room:1"]))
        self.add("room:2")
        self.s.upsert_event(ev("room:3", kind="say"))                      # another key: this one is untouched
        more = self.s.since_key(self.key, first[2])
        self.assertEqual((more[0], self.ids(more)), (False, ["room:2"]))
        quiet = self.s.since_key(self.key, more[2])
        self.assertEqual((quiet[0], self.ids(quiet)), (False, []))

    def test_a_republish_a_leaving_id_and_a_resort_each_send_the_projection_back_to_the_whole_key(self):
        self.add("room:1")
        self.add("room:2")
        cursor = self.s.since_key(self.key, None)[2]
        self.add("room:1", body="edited")                                  # a republish: the event under the key differs
        got = self.s.since_key(self.key, cursor)
        self.assertEqual((got[0], self.ids(got)), (True, ["room:1", "room:2"]))
        cursor = got[2]
        self.s.upsert_event(ev("room:2", kind="system", meta={"event": "woke"}))   # leaves the key
        got = self.s.since_key(self.key, cursor)
        self.assertEqual((got[0], self.ids(got)), (True, ["room:1"]))
        cursor = got[2]
        self.add("room:3")
        got = self.s.since_key(self.key, cursor)
        self.assertEqual((got[0], self.ids(got)), (False, ["room:3"]), "a plain append after the rebuild folds just the tail")
        cursor = got[2]
        self.s.upsert_event(ev("room:2", kind="system", meta={"event": "delivered"}))   # an older id regains the key: re-sorted
        got = self.s.since_key(self.key, cursor)
        self.assertEqual((got[0], self.ids(got)), (True, ["room:1", "room:2", "room:3"]))

    def test_a_cursor_taken_before_a_rebuild_never_skips_what_came_after(self):
        for i in (1, 2, 3):
            self.add(f"room:{i}")
        stale = self.s.since_key(self.key, None)[2]
        self.add("room:2", body="edited")
        self.add("room:4")
        got = self.s.since_key(self.key, stale)
        self.assertEqual((got[0], self.ids(got)), (True, ["room:1", "room:2", "room:3", "room:4"]))


# ------------------------------------------------------------------ the bridge and batch projections against the scans
class Equivalence(unittest.TestCase):
    CHAIRS = ("c1", "c2", "c3")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        cfg = roomconfig.RoomConfig(chairs={"c1": roomconfig.Chair("claude", roles=("ENG",), arc=ARC),
                                            "c2": roomconfig.Chair("claude", roles=("ENG", "REV"), arc=ARC),
                                            "c3": roomconfig.Chair("codex", roles=("OC",), arc=ARC)})
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(cfg))
        self.turn = 0

    def say(self, to, body="b", kind="say", frm="oc", refs=None, **meta):
        return db.record(self.log, self.store, frm=frm, to=to, kind=kind, arc=ARC, body=body, refs=refs or [], meta=meta or None)

    def system(self, chair, event, refs=None, **meta):
        return db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=ARC, refs=refs or [],
                         meta=dict(event=event, chair=chair, **meta))

    def check(self, label=""):
        """Every projection against its scan, for every chair, as the log stands now."""
        store = self.store
        for chair in self.CHAIRS:
            for vias in (None, bridge.READ_VIAS, ("nudge",)):
                for gen in (None, 1, 2):
                    want = scan_delivered(store, chair, vias, gen)
                    got = bridge._delivered(store, chair, vias, gen)
                    ids = {e["id"] for e in store.all_events()} | {"never", "m1"}
                    self.assertEqual({i for i in ids if i in got}, {i for i in ids if i in want}, (label, chair, vias, gen))
            self.assertEqual(bridge.unconfirmed(store, chair), scan_unconfirmed(store, chair), (label, chair))
            for gen in (None, 1, 2):
                for waiting in (False, True):
                    self.assertEqual([e["id"] for e in bridge.unread(store, chair, SEATED, gen, waiting)],
                                     [e["id"] for e in scan_unread(store, chair, SEATED, gen, waiting)], (label, chair, gen, waiting))
            self.assertEqual(set(projections.source_files(store, chair)), scan_sources(store, chair), (label, chair))
            self.assertEqual(batches._newest(store, chair), scan_newest(store, chair), (label, chair))
            for generation, session in ((1, "S1"), (2, "S2"), (None, None)):
                held, want = batches._open(store, chair, generation, session), scan_open(store, chair, generation, session)
                self.assertEqual(held and held["id"], want and want["id"], (label, chair, generation, session))
                if want:
                    self.assertEqual(batches._stage(store, want), scan_stage(store, want), (label, chair))
            got = [{k: v for k, v in a.items() if k != "age_s"} for a in batches.unresolved(store, chair)]
            self.assertEqual(got, scan_unresolved(store, chair), (label, chair))
        names = {n for e in store.all_events() for n in
                 [bridge._base(f) for f in m(e).get("relay_files") or []] + [bridge._base(m(e).get("relay_file"))]
                 + list(m(e).get("mirrored") or {})} | {"nothing.md"}
        old = bridge._twins(bridge._twin_events(store))
        twins = projections.twins(store)
        for name in names:
            self.assertEqual(twins.get(name, name), old.get(name, name), (label, name))
        self.assertEqual(projections.answered_files(store), bridge.answer_relay_files(store.bucket(("mail",))), label)
        for claim in store.bucket(("event", "batch_claim")):
            self.assertEqual(batches._turn_of(store, claim["id"]), scan_turn_of(store, claim["id"]), label)
            self.assertEqual(batches._claim_of(store, m(claim)["batch_id"])["id"], scan_claim_of(store, m(claim)["batch_id"])["id"], label)
        for batch in store.bucket(("event", "batch")):
            self.assertEqual(batches._is_closed(store, batch["id"]), batch["id"] in scan_closed(store), (label, batch["id"]))

    def test_direct_role_label_and_room_mail_through_reads_acks_and_a_second_generation(self):
        self.check("empty")
        direct, other = self.say(["c1"], "direct", kind="order"), self.say(["c2"], "other")
        role, wide = self.say(["@ENG"], "role"), self.say(["room"], "wide")
        both = self.say(["c1", "@REV"], "both")
        self.check("mail")
        got = batches.make(self.store, self.log, "c1", ARC, SEATED, 1, "S1", "wake")
        self.assertIn(direct["id"], got["ids"])
        self.check("batch made")
        self.assertTrue(batches.ack(self.store, self.log, "c1", ARC, 1, "S1", got["batch_id"]))
        self.check("acked")
        later = self.say(["c1"], "later")
        self.assertIn(later["id"], [e["id"] for e in bridge.unread(self.store, "c1", SEATED, 2)])
        self.check("a second generation sees what the first read")
        bridge.deliver(self.store, self.log, "c2", ARC, [other["id"], role["id"], both["id"]], "inbox", generation=1)
        bridge.deliver(self.store, self.log, "c2", ARC, [wide["id"]], "nudge")
        self.check("inbox and nudge reads")
        stale = bridge.settle(self.store, self.log, "c1", ARC, 2e12)         # a floor in the far future: all of it is history
        self.assertEqual(stale, [later["id"]], "what c1's batch already carried is not history to settle")
        self.assertEqual(bridge.settle(self.store, self.log, "c1", ARC, 2e12), [])
        self.check("settled as history")

    def test_a_republished_mail_with_a_new_recipient_is_found_by_the_new_recipient(self):
        first = self.say(["c1"], "to c1")
        self.check("before")
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c2", SEATED)], [])
        self.store.upsert_event(dict(first, to=["c2"]))                    # same id, same key, a different address
        self.check("after the republish")
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c2", SEATED)], [first["id"]])
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c1", SEATED)], [])

    def test_a_role_change_moves_role_mail_with_no_new_event(self):
        mail = self.say(["@REV"], "for the reviewers")
        self.check("c2 holds REV")
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c2", SEATED)], [mail["id"]])
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"c1": roomconfig.Chair("claude", roles=("REV",), arc=ARC),
                                                        "c2": roomconfig.Chair("claude", roles=("ENG",), arc=ARC),
                                                        "c3": roomconfig.Chair("codex", roles=("OC",), arc=ARC)}))
        self.check("c1 holds REV")
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c2", SEATED)], [])
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c1", SEATED)], [mail["id"]])

    def test_the_native_attempt_lifecycle_and_the_legacy_hook_receipts(self):
        epoch = batches.fence(self.store, self.log, "c1", ARC, NATIVE)
        self.check("fenced")
        batches.enable(self.store, self.log, "c1", ARC, NATIVE, epoch)
        order = self.say(["c1"], "switch", kind="order")
        self.check("enabled")
        claim = batches.claim(self.store, self.log, "c1", ARC, SEATED, 1, "S1", NATIVE, epoch)
        self.check("claimed")
        self.assertTrue(batches.bound(self.store, self.log, "c1", ARC, 1, "S1", claim["claim_id"], "t1", NATIVE, epoch))
        self.check("bound")
        self.assertEqual(batches.settled(self.store, self.log, "c1", ARC, 1, "S1", claim["claim_id"], "t1", "interrupted", False,
                                         NATIVE, epoch), "ambiguous")
        self.check("ambiguous")
        self.assertEqual(batches.settled(self.store, self.log, "c1", ARC, 1, "S1", claim["claim_id"], "t1", "answer", False,
                                         NATIVE, epoch), "settled")
        self.check("settled")
        self.assertEqual(list(bridge.unconfirmed(self.store, "c1")), [order["id"]])
        bridge.deliver(self.store, self.log, "c1", ARC, [order["id"]], "inbox")
        self.check("confirmed")
        self.say(["c2"], "legacy")
        got = batches.make(self.store, self.log, "c2", ARC, SEATED, 1, "S1", "wake")
        self.assertTrue(batches.receipt(self.store, self.log, "c2", ARC, 1, "S1", got["batch_id"], "accepted", "queued", "src"))
        self.assertFalse(batches.receipt(self.store, self.log, "c2", ARC, 1, "S1", got["batch_id"], "accepted", "queued", "src"),
                         "one record per (batch, stage, source)")
        self.check("receipted")
        self.assertEqual(batches.receipt_mismatch(self.store, self.log), {"events_without_row": 0, "rows_without_event": 0})

    def test_twins_answers_and_source_files_follow_log_order(self):
        asked = self.say(["jake"], "ask", kind="ask")
        self.say(["c1"], "mirror", relay_files=["a/from_oc_to_c1_1.md", "b\\from_oc_to_c1_2.md"], source_file="A/x.md")
        self.say(["c1", "c2"], "first-wins", relay_file="A/from_oc_to_c1_1.md", source_file="A/y.md")
        self.say(["c2"], "answered", kind="answer", frm="jake", relay_file="A/from_jake_to_c2_9.md", refs=[asked["id"]])
        self.system("c1", "abort_replay", mirrored={"from_oc_to_c1_1.md": "room:99", "z.md": "room:98"})
        self.check("twins")
        self.assertEqual(projections.twins(self.store).get("z.md"), "room:98")

    def test_codex_turn_progress_reads_items_and_completions_without_walking_them(self):
        def alive(turn):
            return any(turn in batches._fold(self.store, kind, make).turns.get("c3", ())
                       for kind, make in (("item", batches._Items), ("turn", batches._Completed)))

        self.system("c3", "item", turn="t1", item="userMessage")
        self.system("c3", "turn", turn="t1", status="started")
        for turn in ("t1", "t2"):
            self.assertEqual(alive(turn), scan_alive(self.store, "c3", turn), turn)
        self.system("c3", "item", turn="t1", item="agentMessage")
        self.system("c3", "turn", turn="t2", status="completed")
        for turn in ("t1", "t2", "t3"):
            self.assertEqual(alive(turn), scan_alive(self.store, "c3", turn), turn)

    def test_a_closed_batch_stays_closed_after_a_late_sent_a_late_receipt_and_a_replay(self):
        self.say(["c1"], "one", kind="order")
        got = batches.make(self.store, self.log, "c1", ARC, SEATED, 1, "S1", "wake")
        self.assertTrue(batches.ack(self.store, self.log, "c1", ARC, 1, "S1", got["batch_id"]))
        batches.sent(self.store, self.log, "c1", ARC, 1, "S1", got["batch_id"], "t1")
        self.assertFalse(batches.receipt(self.store, self.log, "c1", ARC, 1, "S1", got["batch_id"], "accepted", "queued", "src"))
        fresh = Store()
        for e in self.log.since(0):
            fresh.upsert_event(e)
        for store in (self.store, fresh):
            self.assertTrue(batches._is_closed(store, got["batch_id"]))
            self.assertIsNone(batches._open(store, "c1", 1, "S1"))

    def test_closed_ids_answer_as_the_set_of_ids_added_would(self):
        word = batches.CLOSED_WORD
        added = [f"room:{n}" for n in (0, 1, word - 1, word, word + 1, 5 * word + 3, 10_000_000)]
        added += ["room:007", "room:x", "relay-9", None]        # not `room:<canonical n>`: kept whole
        fold = batches._Closed(Store())
        for batch_id in added + ["room:1"]:                     # and a repeat
            fold.add({"meta": {"batch_id": batch_id}})
        never = ["room:2", "room:7", f"room:{word - 2}", f"room:{2 * word}", "room:00", "room:01", "room:", "1", ""]
        self.assertEqual([i for i in added + never if fold.has(i)], added)

    def test_delivered_and_woke_ids_answer_as_the_set_added_would_after_a_replay_and_a_restore(self):
        added = ["room:900", "room:5", "room:40", "m1", "room:007", f"room:{2 ** 63}"]
        never = ["room:6", "room:7", "room:901", "room:00", "room:", "never"]
        for refs in (added[:2], added[2:], added[:1]):                    # out of order, odd ids, and a repeat
            self.system("c1", "delivered", refs=refs, via="inbox", reader_generation=1)
            self.system("c1", "woke", refs=refs)
        fresh = Store()
        for e in self.log.since(0):
            fresh.upsert_event(e)
        for store in (self.store, fresh):
            for held in (projections.delivered(store, "c1"), projections.woken(store, "c1")):
                self.assertEqual([i for i in added + never if i in held], added)
            self.assertEqual(sum(map(len, projections.delivered(store, "c1").sets)), len(added))
        for name, make in (("delivered", projections._Delivered), ("woke", projections._Woken)):
            state = vars(projections.fold(fresh, name, ("event", name), make))
            restored = make(Store())
            vars(restored).update(foldcodec.load(foldcodec.dump(state)))
            self.assertEqual(vars(restored), state, name)
            restored.add({"kind": "system", "refs": ["room:6"],           # a tail row lands on the restored arrays
                          "meta": {"chair": "c1", "via": "inbox", "reader_generation": 1}})
            self.assertNotEqual(foldcodec.digest(vars(restored)), foldcodec.digest(state), name)

    def test_an_insert_between_the_search_and_the_read_does_not_hide_an_id(self):
        held, real = projections._new_ids(), bisect.bisect_left
        projections._add_ids(held, [5, 9], [])

        def racing(a, n):
            at = real(a, n)
            if len(a) == 2:
                a.insert(0, 1)
            return at
        with mock.patch.object(projections.bisect, "bisect_left", racing):
            self.assertIn("room:9", projections.IdSet(held))
        del held[0][0]
        with mock.patch.object(projections.bisect, "bisect_left", racing):
            self.assertIn("room:9", projections.IdView([projections.IdSet(held)]))

    def test_a_view_answers_as_the_union_of_its_sets_and_parses_the_id_once(self):
        sets = []
        for numbers, odd in (([1, 4], ["a"]), ([2], []), ([9], ["room:007"])):
            held = projections._new_ids()
            projections._add_ids(held, numbers, odd)
            sets.append(projections.IdSet(held))
        view, asked = projections.IdView(sets), [f"room:{n}" for n in range(11)] + ["a", "b", "room:007", "room:01", 9, None]
        self.assertEqual([i in view for i in asked], [any(i in s for s in sets) for i in asked])
        with mock.patch.object(projections, "_number", wraps=projections._number) as parse:
            self.assertNotIn("room:100", view)
        self.assertEqual(parse.call_count, 1)

    def test_a_floored_walk_passes_over_older_and_untimed_records_before_asking_about_them(self):
        store = Store()
        state = store.register_fold("mail", ("mail",), projections._Mail)
        at = lambda second: f"2026-12-05T13:25:{second:02d}Z"
        floors = {"c1": bridge.epoch_of({"ts": at(10)}), "room": bridge.epoch_of({"ts": at(30)})}
        rows = (("room:1", 5, ["c1"]), ("room:2", 10, ["c1"]), ("room:3", 20, ["room", "c1"]),
                ("room:4", None, ["c1"]), ("room:5", 40, ["room"]), ("room:6", 25, ["room"]))
        for eid, second, to in rows:                                    # the even ids are hot, the odd ones cold
            row = ev(eid, ts=None if second is None else at(second), to=to)
            state.add(row)
            if int(eid[5:]) % 2 == 0:
                store.events[eid] = row
        for first in ("c1", "room"):     # the walk goes in the groups' insertion order: `room` first proves a skip marks nothing
            state.groups = dict(sorted(state.groups.items(), key=lambda item: item[0][0] != first))
            self.assertEqual(next(iter(state.groups))[0], first)
            asked = []
            with mock.patch.object(store, "first_sight", side_effect=lambda i: i), \
                    mock.patch.object(store, "get_many", side_effect=lambda ids: {i: ev(i) for i in ids}):
                got = projections.mail_where(store, lambda a, arc: a in ("c1", "room"),
                                             lambda address, eid, when: asked.append(eid) or True, floors.get)
            self.assertEqual([e["id"] for e in got], ["room:2", "room:3", "room:5"])
            self.assertEqual(sorted(asked), ["room:3", "room:5"])

    def test_injections_and_their_outcomes_answer_as_the_whole_records_would_after_a_replay_and_a_restore(self):
        sha = "0a" * 32
        shas = [sha, None, "0A" * 32, "0a" * 31, "zz" * 32, sha]           # only an exact lowercase sha256 packs
        typed = [self.system("c1", "inject", session_id="S1", sha256=s) for s in shas]
        self.system("c1", "inject", session_id="S2", sha256=sha)
        want = [{"id": e["id"], "row": e["source"]["rowid"], "t": clock.epoch(e["ts"]), "sha": s, "outcome": None}
                for e, s in zip(typed, shas)]
        ids, outcomes = [e["id"] for e in typed] + ["room:007", "x", None], {}
        for inj, outcome in [(ids[1], "error"), (ids[0], "ok"), (ids[1], "ok"), (ids[2], "ok"), (ids[2], "lost"),
                             (ids[3], None), (ids[3], "error"), (ids[0], "ok"), ("room:007", "ok"), ("x", "error"), (None, "ok")]:
            self.system("c1", "inject_done", inj=inj, outcome=outcome)
            outcomes[inj] = outcome
        for w in want:
            w["outcome"] = outcomes.get(w["id"])
        fresh = Store()
        for e in self.log.since(0):
            fresh.upsert_event(e)
        for store in (self.store, fresh):
            self.assertEqual(prompts.Tailer(self.log, store, ARC)._injects("S1"), want)
        done = projections.fold(fresh, "inject_done", ("event", "inject_done"), projections._InjectDone)
        restored = projections._InjectDone(Store())
        vars(restored).update(foldcodec.load(foldcodec.dump(vars(done))))
        for held in (done, restored):
            self.assertEqual([held.get(i) for i in ids], [outcomes.get(i) for i in ids])
        self.assertEqual(foldcodec.digest(vars(restored)), foldcodec.digest(vars(done)))

    def test_the_packed_mail_groups_ask_keep_for_the_ids_and_epochs_the_events_carry(self):
        store = Store()
        state = store.register_fold("mail", ("mail",), projections._Mail)
        rows = [("room:5", "2026-12-05T13:25:09Z"), ("m1", "2026-12-05T13:25:10Z"), ("room:007", None),
                ("room:9", "not a time"), ("room:11", ["unhashable"]), (f"room:{2 ** 63}", "2026-12-05T13:25:11Z"),
                ("room:6", "2026-12-05T13:25:09+00:00"), ("x", "2026-12-05T13:25:12Z")]    # an offset: the strict parse refuses it
        for eid, ts in rows:                                            # folded, never upserted: every one is cold
            state.add({"id": eid, "ts": ts, "to": ["c1", "@ENG"], "arc": ARC})
        for address in ("c1", "@ENG"):
            asked = []
            projections.mail_where(store, lambda a, arc: a == address, lambda *a: asked.append(a) or False)
            self.assertEqual(asked, [(address, eid, bridge.epoch_of({"ts": ts})) for eid, ts in rows])

    def test_a_replayed_store_projects_what_the_live_one_did(self):
        self.say(["c1"], "one", kind="order")
        got = batches.make(self.store, self.log, "c1", ARC, SEATED, 1, "S1", "wake")
        batches.ack(self.store, self.log, "c1", ARC, 1, "S1", got["batch_id"])
        self.say(["@ENG"], "two")
        live = {c: [e["id"] for e in bridge.unread(self.store, c, SEATED, 1)] for c in self.CHAIRS}
        fresh = Store()
        for e in self.log.since(0):
            fresh.upsert_event(e)
        self.assertEqual({c: [e["id"] for e in bridge.unread(fresh, c, SEATED, 1)] for c in self.CHAIRS}, live)
        self.assertEqual({c: bridge.unconfirmed(fresh, c) for c in self.CHAIRS}, {c: {} for c in self.CHAIRS})


# ------------------------------------------------------------------ a call that changed nothing walks nothing
class NoFullWalks(unittest.TestCase):
    WALKED = (("mail",), ("event", "delivered"), ("event", "batch"), ("event", "batch_acked"), ("event", "batch_settled"),
              ("event", "batch_released"), ("event", "batch_claim"), ("event", "batch_bound"), ("event", "batch_receipt"),
              ("event", "batch_sent"), ("event", "transport_epoch"), ("event", "item"), ("event", "turn"))

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        cfg = roomconfig.RoomConfig(chairs={"c1": roomconfig.Chair("claude", roles=("ENG",), arc=ARC)})
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(cfg))

    def reads(self):
        for _ in range(3):
            bridge.unread(self.store, "c1", SEATED, 1, waiting=True)
            bridge.unconfirmed(self.store, "c1")
            batches.unresolved(self.store, "c1")
            batches._open(self.store, "c1", 1, "S1")
            bridge.settle(self.store, self.log, "c1", ARC, SEATED)
            batches.make(self.store, self.log, "c1", ARC, SEATED, 1, "S1", "wake")

    def test_after_the_first_fold_neither_new_mail_nor_a_repeat_reads_a_whole_bucket(self):
        db.record(self.log, self.store, frm="oc", to=["c1"], kind="say", arc=ARC, body="hello")
        self.reads()
        walked = []
        original = self.store.bucket
        with mock.patch.object(self.store, "bucket", side_effect=lambda *keys: walked.append(keys) or original(*keys)):
            for n in range(3):
                db.record(self.log, self.store, frm="oc", to=["c1"], kind="say", arc=ARC, body=f"more {n}")
                self.reads()
        self.assertEqual([keys for keys in walked if any(k in self.WALKED for k in keys)], [])

    def test_a_projection_only_ever_folds_the_appended_tail(self):
        for n in range(5):
            db.record(self.log, self.store, frm="oc", to=["c1"], kind="say", arc=ARC, body=f"m{n}")
        bridge.unread(self.store, "c1", SEATED, 1)
        added = []
        mail = projections.fold(self.store, "mail", ("mail",), projections._Mail)
        with mock.patch.object(type(mail), "add", autospec=True, side_effect=lambda s, e: added.append(e["id"])):
            bridge.unread(self.store, "c1", SEATED, 1)
            self.assertEqual(added, [])
            sent = db.record(self.log, self.store, frm="oc", to=["c1"], kind="say", arc=ARC, body="new")
            bridge.unread(self.store, "c1", SEATED, 1)
        self.assertEqual(added, [sent["id"]])


if __name__ == "__main__":
    unittest.main()
