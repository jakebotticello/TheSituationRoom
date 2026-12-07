"""occupancy.current_ref (occ W1): the one locked "still the same chair" check that interrupt, stop and keys share, so a
Stop click (or an Enter, or a stop) during a handoff is refused and never lands on the successor. A real Occupancy over a
temp root; no pane, pipe or process is touched.

    python -m unittest room.tests.test_current_ref
"""
import contextlib
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

from room import db, feed, mcp
from room.occupancy import BadGeneration, Occupancy, OccupantRef, Refused, Stale
from room.seating import Seating
from room.store import Store

ARC = "T_arc"


class Pane:
    """An adapter whose interrupt and stop only record what reached them."""

    def __init__(self):
        self.got = []

    def interrupt(self, handle):
        self.got.append(("interrupt", handle["key"]))
        return {"bytes": 1}

    def stop(self, handle, others=()):
        self.got.append(("stop", handle["key"]))
        return {"stopped": handle["generation"]}

    def state(self, handle):
        return "idle"


@contextlib.contextmanager
def rig():
    """(occupancy, adapter) with chair cc5 held by generation 2, a pane handle for keys, stop and interrupt."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        store, log = Store(), db.Log(tmp / "room.db")
        try:
            room = mcp.Room(store, log, ARC, chairs=mcp.Chairs(tmp / "t.json"))
            pane = Pane()
            occ = Occupancy(Seating(tmp / "seating.json", chairs=("cc5",), arc=ARC), {"cc5": pane}, room.chairs, room,
                            stopper=lambda fn: None)
            occ._set("cc5", "current", OccupantRef("cc5", 2, "s2", {"key": "cc5.g2", "generation": 2, "dir": str(tmp)}, {}))
            yield occ, pane
        finally:
            log.close()


class CurrentRef(unittest.TestCase):
    def acts(self, occ):
        return {"interrupt": lambda g: occ.interrupt("cc5", g),
                "stop": lambda g: occ.stop("cc5", g),
                "keys": lambda g: feed.keys(occ, "cc5", g, "\x1b")}

    def test_a_stale_or_bad_generation_is_refused_the_same_way_on_all_three_paths(self):
        with rig() as (occ, pane), mock.patch.object(feed.shim, "keys", side_effect=AssertionError("keys reached a pipe")):
            for name, act in self.acts(occ).items():
                with self.subTest(path=name):
                    with self.assertRaises(Stale) as c:
                        act(1)
                    self.assertIn("is at generation 2, not 1", str(c.exception))
                    with self.assertRaises(BadGeneration):
                        act("2")
            self.assertEqual(pane.got, [], "nothing reached the pane on any refused path")

    def test_the_current_generation_goes_through_on_all_three(self):
        with rig() as (occ, pane), mock.patch.object(feed.shim, "keys", return_value={"bytes": 1}) as sent:
            self.assertEqual(occ.interrupt("cc5", 2)["echo"], {"bytes": 1})
            self.assertEqual(feed.keys(occ, "cc5", 2, "\x1b"), {"bytes": 1})
            self.assertEqual(occ.stop("cc5", 2), {"stopping": 2})
        self.assertEqual(pane.got, [("interrupt", "cc5.g2")])
        self.assertEqual(sent.call_count, 1)

    def test_an_empty_chair_is_refused_not_stale(self):
        with rig() as (occ, _):
            occ._set("cc5", "current", None)
            for name, act in self.acts(occ).items():
                if name == "keys":
                    continue                      # keys says "no pane" first (FeedError, 404), as it always has
                with self.subTest(path=name), self.assertRaises(Refused):
                    act(2)

    def test_the_act_runs_under_the_chair_lock_so_a_handoff_cannot_slip_in_between(self):
        """interrupt skipped the lock that stop takes: a handoff activating between its check and its Esc landed the
        Esc on the successor. Now another holder of the chair lock waits until the act is done."""
        with rig() as (occ, pane):
            inside, release, order = threading.Event(), threading.Event(), []

            def slow_interrupt(handle):
                inside.set()
                release.wait(5)
                order.append("interrupt done")
                return {"bytes": 1}
            pane.interrupt = slow_interrupt
            t = threading.Thread(target=occ.interrupt, args=("cc5", 2))
            t.start()
            self.assertTrue(inside.wait(5))

            def handoff_activates():
                with occ._chair("cc5"):
                    order.append("successor current")
            h = threading.Thread(target=handoff_activates)
            h.start()
            h.join(0.3)
            self.assertTrue(h.is_alive(), "the successor could not take the chair while the Esc was in flight")
            release.set()
            t.join(5)
            h.join(5)
            self.assertEqual(order, ["interrupt done", "successor current"])


if __name__ == "__main__":
    unittest.main()
