"""The two scans /api/state's delivery rows run per chair (P54-50 Fix 4): batches.unresolved and bridge.unconfirmed keep what
they have already passed over, so a call walks the claims still open and the ids still unread, not the chair's whole history.

    python -m unittest room.tests.test_delivery_scans
"""
import pathlib
import random
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import batches, bridge, db, native_watch, projections
from room.store import Store

ARC = "T_arc"
CHAIRS = ("c1", "c2")


def _m_ids(ev, batch_id):
    if ev is None:
        raise KeyError(batch_id)
    return (ev.get("meta") or {}).get("ids") or []


def old_unresolved(store, chair):
    """The scan as it was before Fix 4: every claim the chair ever made, closed ones skipped one by one (age_s left out)."""
    out = []
    for c in list(batches._fold(store, "batch_claim", batches._Claims).by_chair.get(batches._key(chair), ())):
        m = batches._m(c)
        if batches._is_closed(store, m["batch_id"]):
            continue
        rec = batches._fold(store, "batch", batches._Batches).by_id.get(m["batch_id"])          # the lookup as it was, no memo
        ids = _m_ids(rec if rec is not None else store.get(m["batch_id"]), m["batch_id"])
        stage = batches._stage(store, {"id": m["batch_id"]})
        out.append({"batch_id": m["batch_id"], "claim_id": c["id"], "stage": "needs_resolve" if stage == "ambiguous" else stage,
                    "bound": batches._turn_of(store, c["id"]) is not None, "ids": ids})
    return out


def old_unconfirmed(store, chair):
    read = projections.delivered(store, chair, bridge.READ_VIAS)
    return {i: sent_at for i, sent_at in projections.settled(store, chair).items() if i not in read}


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.n = 0

    def event(self, **meta):
        return db.record(self.log, self.store, frm="room", to=[meta["chair"]], kind="system", arc=ARC, meta=meta)

    def claimed(self, chair, mail_ids=("m",)):
        """A batch and its native claim: -> (batch id, claim id)."""
        batch = self.event(event="batch", chair=chair, ids=list(mail_ids), generation=1, session="S1")["id"]
        claim = self.event(event="batch_claim", chair=chair, batch_id=batch, generation=1, session="S1")["id"]
        return batch, claim

    def release(self, chair, batch):
        self.event(event="batch_released", chair=chair, batch_id=batch)

    def settle(self, chair, batch, claim, ids, sent_at="t"):
        self.event(event="batch_settled", chair=chair, batch_id=batch, claim_id=claim, ids=list(ids), sent_at=sent_at)
        self.event(event="batch_acked", chair=chair, batch_id=batch)

    def read(self, chair, ids, via="inbox"):
        db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=ARC, refs=list(ids),
                  meta={"event": "delivered", "chair": chair, "via": via})


class Unresolved(Rig):
    def test_a_call_looks_only_at_the_open_claims_and_the_new_ones(self):
        for _ in range(300):
            batch, _ = self.claimed("c1")
            self.release("c1", batch)
        open_batch, open_claim = self.claimed("c1")
        with mock.patch.object(batches, "_is_closed", wraps=batches._is_closed) as closed:
            self.assertEqual([a["claim_id"] for a in batches.unresolved(self.store, "c1")], [open_claim])
            first = closed.call_count
            closed.reset_mock()
            for _ in range(3):
                self.assertEqual([a["claim_id"] for a in batches.unresolved(self.store, "c1")], [open_claim])
        self.assertGreaterEqual(first, 301)                                  # the first call after a boot walks the history once
        self.assertLessEqual(closed.call_count, 3, "three calls with nothing appended re-test only the one open claim")

    def test_a_claim_appended_after_a_call_is_found_by_the_next_and_a_closed_one_never_returns(self):
        b1, c1 = self.claimed("c1")
        self.assertEqual([a["claim_id"] for a in batches.unresolved(self.store, "c1")], [c1])
        b2, c2 = self.claimed("c1")
        self.assertEqual([a["claim_id"] for a in batches.unresolved(self.store, "c1")], [c1, c2])          # log order
        self.release("c1", b1)
        self.assertEqual([a["claim_id"] for a in batches.unresolved(self.store, "c1")], [c2])
        self.assertEqual(batches.unresolved(self.store, "c2"), [])

    def test_the_cursor_moves_under_the_store_lock_and_a_claim_filed_mid_call_waits_for_the_next(self):
        self.claimed("c1")
        owned, filer = [], threading.Thread(target=lambda: self.claimed("c1"), daemon=True)
        real = batches._is_closed

        def closed(store, batch_id):
            owned.append(store.lock._is_owned())
            if not filer.is_alive() and not filer.ident:
                filer.start()
                filer.join(0.3)                                              # it waits for the lock this call holds
            return real(store, batch_id)
        with mock.patch.object(batches, "_is_closed", side_effect=closed):
            first = batches.unresolved(self.store, "c1")
        filer.join(5)
        self.assertTrue(owned and all(owned), "the cursor is read and written with the Store lock held")
        self.assertEqual(len(first), 1)                                      # the claim another thread filed meanwhile is not in this snapshot
        self.assertEqual(len(batches.unresolved(self.store, "c1")), 2)       # and it is not passed over

    def test_an_unreadable_batch_still_raises_and_is_never_skipped(self):
        self.event(event="batch_claim", chair="c1", batch_id="room:nowhere")
        with self.assertRaises(KeyError):
            batches.unresolved(self.store, "c1")
        with self.assertRaises(KeyError):
            batches.unresolved(self.store, "c1")


class Unconfirmed(Rig):
    def test_a_call_walks_the_ids_still_unread_not_the_whole_history(self):
        ids = [f"room:{n}" for n in range(1000, 1500)]
        batch, claim = self.claimed("c1", ids)
        self.settle("c1", batch, claim, ids + ["room:9999"])
        self.read("c1", ids)
        tests = []
        real = projections.IdView.__contains__

        def counted(view, item):
            tests.append(item)
            return real(view, item)
        with mock.patch.object(projections.IdView, "__contains__", counted):
            self.assertEqual(list(bridge.unconfirmed(self.store, "c1")), ["room:9999"])
            first = len(tests)
            del tests[:]
            for _ in range(3):
                self.assertEqual(list(bridge.unconfirmed(self.store, "c1")), ["room:9999"])
        self.assertGreaterEqual(first, 501)                                  # the first call settles every id once
        self.assertLessEqual(len(tests), 3, "three calls with nothing new test only the one unread id")

    def test_an_id_read_later_leaves_for_good_and_a_new_settle_joins(self):
        batch, claim = self.claimed("c1", ["a", "b"])
        self.settle("c1", batch, claim, ["a", "b"], "t1")
        self.assertEqual(bridge.unconfirmed(self.store, "c1"), {"a": "t1", "b": "t1"})
        self.read("c1", ["a"])
        self.assertEqual(bridge.unconfirmed(self.store, "c1"), {"b": "t1"})
        b2, c2 = self.claimed("c1", ["c"])
        self.settle("c1", b2, c2, ["c", "b"], "t2")                          # b was settled first: its sent_at stays
        self.assertEqual(bridge.unconfirmed(self.store, "c1"), {"b": "t1", "c": "t2"})
        self.read("c1", ["b", "c"], via="removed")                           # a removal is not a read
        self.assertEqual(bridge.unconfirmed(self.store, "c1"), {"b": "t1", "c": "t2"})


class Equivalence(Rig):
    def test_both_scans_equal_the_old_full_scans_after_every_step_of_a_seeded_log(self):
        rnd, open_claims, unsettled = random.Random(54), {c: [] for c in CHAIRS}, {c: [] for c in CHAIRS}
        for step in range(160):
            chair = rnd.choice(CHAIRS)
            op = rnd.choice(("claim", "claim", "release", "bind", "receipt", "settle", "settle", "read", "rebuild"))
            if op == "claim":
                ids = [f"m{self.n + i}" for i in range(rnd.randint(1, 3))]
                self.n += len(ids)
                batch, claim = self.claimed(chair, ids)
                open_claims[chair].append((batch, claim, ids))
            elif op == "release" and open_claims[chair]:
                self.release(chair, open_claims[chair].pop(rnd.randrange(len(open_claims[chair])))[0])
            elif op == "bind" and open_claims[chair]:
                batch, claim, _ = rnd.choice(open_claims[chair])
                self.event(event="batch_bound", chair=chair, batch_id=batch, claim_id=claim, turn_id=f"t{step}")
            elif op == "receipt" and open_claims[chair]:
                batch, _, _ = rnd.choice(open_claims[chair])
                self.event(event="batch_receipt", chair=chair, batch_id=batch, stage=rnd.choice(("accepted", "ambiguous")),
                           source="s", transport="native")
            elif op == "settle" and open_claims[chair]:
                batch, claim, ids = open_claims[chair].pop(rnd.randrange(len(open_claims[chair])))
                self.settle(chair, batch, claim, ids + ["m0"], f"t{step}")
                unsettled[chair] += ids
            elif op == "read" and unsettled[chair]:
                self.read(chair, [unsettled[chair].pop(rnd.randrange(len(unsettled[chair])))], via=rnd.choice(("inbox", "batch", "removed")))
            elif op == "rebuild":
                for key in ("batch_claim", "batch_settled"):
                    self.store._changed(("event", key))                      # a Fold rebuild: its pruned view starts again
            for c in CHAIRS:
                got = [{k: v for k, v in a.items() if k != "age_s"} for a in batches.unresolved(self.store, c)]
                self.assertEqual(got, old_unresolved(self.store, c), f"unresolved {c} after step {step} {op}")
                self.assertEqual(list(bridge.unconfirmed(self.store, c).items()), list(old_unconfirmed(self.store, c).items()),
                                 f"unconfirmed {c} after step {step} {op}")


class Laps(Rig):
    def test_delivery_rows_times_its_two_scans_into_the_laps_it_is_given(self):
        room = types.SimpleNamespace(store=self.store, occupancy=types.SimpleNamespace(adapters={"c1": 1, "c2": 1}))
        laps = {}
        native_watch.delivery_rows(room, laps=laps)
        self.assertEqual(sorted(laps), ["unconfirmed", "unresolved"])
        self.assertTrue(all(v >= 0 for v in laps.values()))
        native_watch.delivery_rows(room)                                     # no laps asked: nothing changes


if __name__ == "__main__":
    unittest.main()
