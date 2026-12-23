"""P55-3 / F1: `_Batches.by_id` is a FIFO window of BY_ID_KEEP batches, and unresolved() still names every standing native attempt
once its batch has left the window (read back by id from the log), or raises when it cannot read the batch. A claim is never
skipped: dropping one would unblock dispatch and resend mail the model may already have.

    python -m unittest room.tests.test_batch_by_id_window
"""
import pathlib
import tempfile
import unittest
from unittest import mock

from room import batches, db, eviction
from room.store import Store

ARC = "T_arc"
SEATED = 1.0
G, S = 1, "S1"
NATIVE = "native"


class Rig:
    """A store and a log; `keep` patches BY_ID_KEEP (None leaves the default), `evict` registers eviction's folds with a one-event
    hot window so a batch event leaves the Store's hot dict and only SQLite holds it."""

    def __init__(self, case, keep=2, evict=False):
        tmp = tempfile.TemporaryDirectory()
        case.addCleanup(tmp.cleanup)
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        case.addCleanup(self.log.close)
        if keep is not None:
            patch = mock.patch.object(batches, "BY_ID_KEEP", keep)
            patch.start()
            case.addCleanup(patch.stop)
        self.store = Store()
        if evict:
            with mock.patch.object(eviction, "CAP", 1), mock.patch.object(eviction, "HYSTERESIS", 0), \
                    mock.patch("room.steward.is_steward_room", return_value=False):
                eviction.register(self.store, self.log)
        self.epochs = {}

    def chair(self, name):
        self.epochs[name] = batches.fence(self.store, self.log, name, ARC, NATIVE)
        batches.enable(self.store, self.log, name, ARC, NATIVE, self.epochs[name])

    def mail(self, chair, body="switch now"):
        return db.record(self.log, self.store, frm="oc", to=[chair], kind="order", arc=ARC, body=body)

    def claim(self, chair, body="switch now"):
        self.mail(chair, body)
        c = batches.claim(self.store, self.log, chair, ARC, SEATED, G, S, NATIVE, self.epochs[chair])
        assert c is not None
        return c

    def bind(self, chair, c, turn="t1"):
        return batches.bound(self.store, self.log, chair, ARC, G, S, c["claim_id"], turn, NATIVE, self.epochs[chair])

    def settle(self, chair, c, turn="t1"):
        return batches.settled(self.store, self.log, chair, ARC, G, S, c["claim_id"], turn, "answer", False, NATIVE, self.epochs[chair])

    def receipt(self, chair, c, stage):
        return batches.receipt(self.store, self.log, chair, ARC, G, S, c["batch_id"], stage, "rpc", NATIVE, transport=NATIVE,
                               epoch=self.epochs[chair], body_sha256=c["body_sha256"], claim_id=c["claim_id"])

    def churn(self, chair, n):
        """n whole claim, bind, settle cycles on `chair`: n more batches in the window, none left standing."""
        for i in range(n):
            c = self.claim(chair, f"churn {i}")
            assert self.bind(chair, c, f"t{i}") and self.settle(chair, c, f"t{i}") == "settled"

    def standing(self, store, chair):
        return [{k: v for k, v in a.items() if k != "age_s"} for a in batches.unresolved(store, chair)]

    def window(self, store=None):
        return batches._fold(store or self.store, "batch", batches._Batches).by_id


def want(c, stage, bound):
    return {"batch_id": c["batch_id"], "claim_id": c["claim_id"], "stage": stage, "bound": bound, "ids": c["ids"]}


class Window(unittest.TestCase):
    def test_the_window_is_fifo_holds_the_newest_and_a_read_does_not_refresh_it(self):
        r = Rig(self)
        r.chair("c1")
        r.chair("c2")
        first = r.claim("c1")
        r.churn("c2", 4)
        ids = [e["id"] for e in r.log.since(0) if (e["meta"] or {}).get("event") == "batch"]
        self.assertEqual(len(ids), 5)
        self.assertEqual(list(r.window()), ids[-2:])                          # the last two, in insertion order
        self.assertNotIn(first["batch_id"], r.window())
        r.standing(r.store, "c1")                                              # a read of the old claim moves nothing
        self.assertEqual(list(r.window()), ids[-2:])
        self.assertEqual(batches._fold(r.store, "batch", batches._Batches).newest["c1"]["id"], first["batch_id"])   # newest keeps its own

    def test_the_default_window_with_eager_folds_keeps_every_batch_of_a_small_room(self):
        r = Rig(self, keep=None, evict=False)
        r.chair("c1")
        c = r.claim("c1")
        r.chair("c2")
        r.churn("c2", 3)
        self.assertEqual(batches.BY_ID_KEEP, 1000)
        self.assertIn(c["batch_id"], r.window())
        self.assertEqual(r.standing(r.store, "c1"), [want(c, "claimed", False)])
        eager = Rig(self, keep=None, evict=True)                               # eviction's own registration, default window
        eager.chair("c1")
        e = eager.claim("c1")
        self.assertEqual(eager.standing(eager.store, "c1"), [want(e, "claimed", False)])

    def test_an_old_claim_outside_the_window_is_still_standing_in_every_stage(self):
        stages = {
            "claimed": (lambda r, c: None, "claimed", False),
            "claimed and bound": (lambda r, c: r.bind("c1", c), "claimed", True),
            "accepted": (lambda r, c: r.receipt("c1", c, "accepted"), "accepted", False),
            "ambiguous": (lambda r, c: r.receipt("c1", c, "ambiguous"), "needs_resolve", False),
        }
        for label, (act, stage, bound) in stages.items():
            with self.subTest(label):
                r = Rig(self)
                r.chair("c1")
                r.chair("c2")
                c = r.claim("c1")
                act(r, c)
                before = r.standing(r.store, "c1")
                self.assertEqual(before, [want(c, stage, bound)])
                r.churn("c2", 4)
                self.assertNotIn(c["batch_id"], r.window())                    # the precondition: it left the window
                self.assertEqual(r.standing(r.store, "c1"), before)
                self.assertEqual(r.standing(r.store, "c2"), [])
                r.mail("c1", "more")
                self.assertIsNone(batches.make(r.store, r.log, "c1", ARC, SEATED, G, S, "wake", transport=NATIVE,
                                               epoch=r.epochs["c1"]))          # it still blocks new mail for its chair

    def test_a_claim_closes_for_good_after_it_left_the_window(self):
        r = Rig(self)
        r.chair("c1")
        r.chair("c2")
        c = r.claim("c1")
        r.bind("c1", c)
        r.churn("c2", 4)
        self.assertEqual(r.settle("c1", c), "settled")
        self.assertEqual(r.standing(r.store, "c1"), [])

    def test_a_batch_read_back_from_sqlite_after_it_left_the_hot_events_and_the_window(self):
        r = Rig(self, evict=True)
        r.chair("c1")
        r.chair("c2")
        c = r.claim("c1")
        r.churn("c2", 4)
        self.assertNotIn(c["batch_id"], r.window())
        self.assertNotIn(c["batch_id"], r.store.events)                        # evicted from the hot dict: only the log holds it
        self.assertEqual(r.standing(r.store, "c1"), [want(c, "claimed", False)])

    def test_a_claim_whose_batch_is_nowhere_raises_and_is_never_skipped(self):
        for evict in (False, True):
            with self.subTest(evict=evict):
                r = Rig(self, evict=evict)
                r.chair("c1")
                db.record(r.log, r.store, frm="room", to=["c1"], kind="system", arc=ARC, body="batch_claim c1",
                          meta=dict(event="batch_claim", chair="c1", generation=G, session=S, batch_id="room:999999",
                                    transport=NATIVE, epoch=r.epochs["c1"], body_sha256="x"))
                with self.assertRaises(KeyError):
                    batches.unresolved(r.store, "c1")

    def test_a_restart_replays_with_a_bounded_window_and_the_standing_attempt_survives(self):
        r = Rig(self)
        r.chair("c1")
        r.chair("c2")
        c = r.claim("c1")
        r.bind("c1", c)
        r.receipt("c1", c, "accepted")
        r.churn("c2", 4)
        for eager in (False, True):
            with self.subTest(eager=eager):
                reborn = Store()
                if eager:
                    with mock.patch("room.steward.is_steward_room", return_value=False):
                        eviction.register(reborn, r.log)
                db.replay(r.log, reborn)
                self.assertLessEqual(len(r.window(reborn)), 2)
                self.assertEqual(r.standing(reborn, "c1"), [want(c, "accepted", True)])
                self.assertEqual(r.standing(reborn, "c2"), [])


if __name__ == "__main__":
    unittest.main()
