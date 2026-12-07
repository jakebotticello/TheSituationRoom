"""Releasing a room chair (oc _801): Occupancy.stop and POST /api/chair/stop. A stop is CLAIMED under the chair's lock and
only its proof makes the chair vacant (cxc2 F1). The fake adapter from test_occupancy stands in for a vendor, so no real
process starts; a stopper that holds its work lets a test look at a stop that is claimed but not yet run.

    python -m unittest room.tests.test_stop
"""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from room import db, mcp
from room.adapter import AdapterError
from room.occupancy import Occupancy, Refused, Stale
from room.seating import Seating
from room.server import make_server
from room.store import Store
from room.tests.test_occupancy import FakeAdapter

ARC = "T_arc"
ORIGIN = "http://127.0.0.1:1"


class Adapter(FakeAdapter):
    """FakeAdapter, plus: a boot finds each generation's handle from its seating row (as lane T's handle_of does), and a
    stop can be made to fail the way a pane that will not die does."""

    def __init__(self, ws):
        super().__init__(ws)
        self.by_generation, self.refuse_stop = {}, None

    def spawn(self, req):
        echo, h = super().spawn(req)
        self.by_generation[req.generation] = h
        return echo, h

    def handle_of(self, row):
        return self.by_generation.get(row.get("generation"))

    def stop(self, h, others=()):
        if self.refuse_stop:
            raise AdapterError(self.refuse_stop)
        return super().stop(h, others)


class Rig(unittest.TestCase):
    """The room in a temp root with one fake-adapter chair; no tests of its own."""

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
        self.a = Adapter(self.ws)
        self.held = []
        self.occ = self.occupancy()

    def occupancy(self, hold=False):
        stopper = self.held.append if hold else (lambda fn: fn())
        occ = Occupancy(self.seating, {"x1": self.a}, self.chairs, self.room, stopper=stopper)
        self.room.occupancy = occ
        self.seating.adapters = {"x1": self.a}
        self.seating.witness = occ.state
        return occ

    def events(self, name):
        with self.store.lock:
            return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == name]

    def seated(self):
        self.occ.spawn("x1", ORIGIN)
        return self.occ.ref("x1")

    def row(self):
        return self.seating.merge([])[0]


class Stop(Rig):
    def test_a_live_chair_is_stopped_revoked_and_shown_vacant_once_proven(self):
        cur = self.seated()
        self.assertEqual(self.occ.stop("x1", cur.generation), {"stopping": cur.generation})
        self.assertFalse(cur.handle.alive, "the adapter's own stop ran on the recorded handle")
        self.assertIsNone(self.occ.ref("x1"))
        self.assertEqual(self.chairs.generations("x1"), set(), "its credential is revoked")
        row = self.row()
        self.assertEqual((row["state"], row["can"], row["vacated"]["generation"]), ("vacant", ["spawn"], cur.generation))
        self.assertEqual(self.events("occupant_stopping")[-1]["meta"]["how"], "stop")
        vac = self.events("occupant_vacated")[-1]["meta"]
        self.assertEqual((vac["how"], vac["result"]), ("stop", {"stopped": cur.generation, "proven": True}))

    def test_a_stale_generation_is_refused_and_stops_nothing(self):
        cur = self.seated()
        with self.assertRaises(Stale) as cm:
            self.occ.stop("x1", cur.generation + 1)
        self.assertIn(f"generation {cur.generation}, not {cur.generation + 1}", str(cm.exception))
        self.assertTrue(cur.handle.alive)
        self.assertIs(self.occ.ref("x1"), cur)
        self.assertEqual(self.chairs.generations("x1"), {cur.generation})

    def test_a_vacant_chair_or_one_with_no_recorded_process_is_refused_by_name(self):
        with self.assertRaises(Refused) as cm:
            self.occ.stop("x1", 1)                     # never seated
        self.assertIn("x1 has no occupant", str(cm.exception))
        cur = self.seated()
        cur.handle = None
        with self.assertRaises(Refused) as cm:
            self.occ.stop("x1", cur.generation)
        self.assertIn("no recorded process", str(cm.exception))

    def test_a_chair_whose_process_is_already_gone_is_still_released(self):
        cur = self.seated()
        cur.handle.alive = False                      # it died on its own before the click
        self.assertEqual(self.occ.stop("x1", cur.generation), {"stopping": cur.generation})
        self.assertIsNone(self.occ.ref("x1"))
        self.assertEqual(self.row()["state"], "vacant")

    def test_a_stop_that_fails_stays_visible_and_can_be_tried_again(self):
        """cxc2 F1 (1): the still-running process stays reachable, the chair is never shown vacant on a failed stop."""
        cur = self.seated()
        self.a.refuse_stop = "the pane would not die"
        self.occ.stop("x1", cur.generation)
        self.assertIs(self.occ.ref("x1"), cur, "still this occupant: its handle is kept for the retry")
        self.assertFalse(cur.stopping)
        row = self.row()
        self.assertNotEqual(row["state"], "vacant")
        self.assertIn("would not die", str(row["stop_failed"]["result"]))
        self.assertEqual(len(self.events("occupant_stop_failed")), 1)
        self.assertEqual(self.events("occupant_vacated"), [])
        self.a.refuse_stop = None
        self.occ.stop("x1", cur.generation)            # the same generation, stopped again
        self.assertFalse(cur.handle.alive)
        self.assertEqual(self.row()["state"], "vacant")
        self.assertFalse(self.seating.last("x1").get("stop_failed"), "the proof clears the failure")

    def test_a_result_without_the_proven_flag_reads_as_not_proven(self):
        """occ _121: the fence rests on one check; a result shape that ever loses the flag must never vacate a chair."""
        cur = self.seated()
        from unittest import mock
        with mock.patch.object(self.occ, "_stop", return_value={"stopped": cur.generation}):
            self.occ.stop("x1", cur.generation)
        self.assertIs(self.occ.ref("x1"), cur)
        self.assertNotEqual(self.row()["state"], "vacant")
        self.assertTrue(self.row()["stop_failed"])

    def test_nothing_goes_over_a_stop_that_is_claimed_and_not_proven(self):
        """cxc2 F1: no spawn, handoff, delivery or second stop while it is stopping."""
        cur = self.seated()
        self.occ = self.occupancy(hold=True)
        self.occ._set("x1", "current", cur)
        self.occ.stop("x1", cur.generation)
        self.assertTrue(cur.handle.alive, "claimed, not yet run")
        self.assertEqual((self.row()["state"], self.row()["can"]), ("stopping", []))
        with self.assertRaises(AdapterError) as cm:
            self.occ.spawn("x1", ORIGIN)
        self.assertEqual(cm.exception.status, 409)
        with self.assertRaises(Refused):
            self.occ.handoff("x1", ORIGIN, "doc")
        with self.assertRaises(AdapterError):
            self.occ.deliver("x1", "hello")
        with self.assertRaises(Refused):
            self.occ.stop("x1", cur.generation)
        self.held.pop()()                               # the stop runs and proves itself
        self.assertEqual(self.row()["state"], "vacant")
        self.occ.spawn("x1", ORIGIN)                    # and now a spawn is allowed
        self.assertGreater(self.occ.ref("x1").generation, cur.generation)

    def test_a_restart_while_a_stop_is_pending_finishes_it_on_the_same_process(self):
        """cxc2 F1 (2): the daemon dies after the claim and before the proof; the boot stops that recorded handle."""
        cur = self.seated()
        self.occ = self.occupancy(hold=True)
        self.occ._set("x1", "current", cur)
        self.occ.stop("x1", cur.generation)
        self.held.clear()                               # the daemon dies: the stop thread never ran
        self.assertTrue(cur.handle.alive)
        self.assertEqual(self.seating.last("x1")["stopping"]["generation"], cur.generation)
        self.occ = self.occupancy()                     # the next boot
        self.occ.restore()
        self.assertFalse(cur.handle.alive, "the boot stopped the very handle the row recorded")
        self.assertIsNone(self.occ.ref("x1"))
        self.assertEqual(self.row()["state"], "vacant")
        self.assertEqual(self.events("occupant_stopping")[-1]["meta"]["after"], "restart")

    def test_a_stopped_chair_stays_empty_across_a_restart_and_the_next_spawn_seats_it(self):
        cur = self.seated()
        self.occ.stop("x1", cur.generation)
        self.occ = self.occupancy()
        self.occ.restore()
        self.assertIsNone(self.occ.ref("x1"), "a boot does not bring a stopped chair back")
        self.occ.spawn("x1", ORIGIN)
        nxt = self.occ.ref("x1")
        self.assertGreater(nxt.generation, cur.generation)
        self.assertNotIn("vacated", self.seating.last("x1"))
        self.assertNotEqual(self.row()["state"], "vacant")

    def test_a_migration_abort_takes_the_same_path(self):
        """oc _822 L4: vacate (a migration's abort) is claimed and proven the same way, and stays down across a restart."""
        cur = self.seated()
        self.assertEqual(self.occ.vacate("x1", "migration abc aborted"), {"vacated": cur.generation})
        self.assertFalse(cur.handle.alive)
        self.assertEqual(self.events("occupant_vacated")[-1]["meta"]["how"], "migration abort")
        self.occ = self.occupancy()
        self.occ.restore()
        self.assertIsNone(self.occ.ref("x1"))


class Regrant(Rig):
    """oc#23 (oc room:6077/6144, cxc2 room:6116): a stop revokes first, so nothing acts while it runs, and a stop that
    fails gives the chair back EXACTLY what it revoked. The credential store records the move and a stop-claim receipt
    in one write; a crash anywhere in the stop leaves either the receipt to roll back or a claimed row to finish."""

    def token(self, g):
        return self.chairs.mint("x1", g)             # the live token: mint keeps it

    def reboot(self, hold=False):
        """A daemon restart: the credential store read back from disk, a fresh occupancy, restore()."""
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        stopper = self.held.append if hold else (lambda fn: fn())
        self.occ = Occupancy(self.seating, {"x1": self.a}, self.chairs, self.room, stopper=stopper)
        self.occ.restore()
        return self.occ

    def test_a_stop_that_fails_gives_the_chair_back_its_own_credential(self):
        cur = self.seated()
        tok = self.token(cur.generation)
        self.a.refuse_stop = "the pane would not die"
        self.occ.stop("x1", cur.generation)
        self.assertEqual(self.chairs.verify("x1", tok), cur.generation)
        self.assertEqual(self.occ.principal("x1", tok).role, "current")
        self.assertEqual(self.chairs.claims(), {})

    def test_a_proven_stop_leaves_the_credential_dead_and_no_receipt(self):
        cur = self.seated()
        tok = self.token(cur.generation)
        self.occ.stop("x1", cur.generation)
        self.assertIsNone(self.chairs.verify("x1", tok))
        with self.assertRaises(Stale):
            self.occ.principal("x1", tok)
        self.assertEqual(self.chairs.claims(), {})

    def test_a_failed_stop_then_a_restart_leaves_a_claude_chair_able_to_reach_the_room(self):
        """oc room:6232: the receipt is consumed at the failure, so the keys are already back; the restart reattaches the
        surviving pane (restore, no spawn, no new token) and its own token still grants."""
        cur = self.seated()
        tok = self.token(cur.generation)
        self.a.refuse_stop = "the pane would not die"
        self.occ.stop("x1", cur.generation)
        spawned = len(self.a.spawned)
        occ = self.reboot()
        self.assertEqual(len(self.a.spawned), spawned, "a Claude-like chair is reattached, never respawned")
        self.assertEqual(occ.ref("x1").generation, cur.generation)
        self.assertEqual(occ.principal("x1", tok).role, "current")
        self.assertEqual(occ.chairs.claims(), {})

    def test_only_what_this_stop_revoked_comes_back(self):
        """Generation 1 also holds the bare chair key; a key revoked by anything else (a burned candidate) stays dead."""
        cur = self.seated()
        self.assertEqual(cur.generation, 1)
        bare = self.chairs.mint("x1")
        burned = self.chairs.mint("x1", 2)
        self.chairs.revoke("x1", 2)
        self.a.refuse_stop = "the pane would not die"
        self.occ.stop("x1", cur.generation)
        self.assertEqual(self.chairs.verify("x1", bare), 1)
        self.assertEqual(self.chairs.verify("x1", self.token(1)), 1)
        self.assertIsNone(self.chairs.verify("x1", burned))

    def test_a_crash_between_the_revoke_and_the_row_write_is_rolled_back_at_boot(self):
        """cxc2 room:6116: a Claude pane outlives the daemon and nothing re-mints its credential, so the receipt does."""
        cur = self.seated()
        tok = self.token(cur.generation)
        self.chairs.claim_stop("x1", cur.generation)   # the revoke landed; the daemon died before the seating write
        self.assertIsNone(self.chairs.verify("x1", tok))
        occ = self.reboot()
        self.assertEqual(occ.chairs.verify("x1", tok), cur.generation)
        self.assertEqual(occ.chairs.claims(), {})
        self.assertTrue(cur.handle.alive, "nothing was stopped: the stop was never claimed on the record")

    def test_a_boot_that_finishes_a_claimed_stop_and_fails_restores_the_credential(self):
        cur = self.seated()
        tok = self.token(cur.generation)
        self.occ = self.occupancy(hold=True)
        self.occ._set("x1", "current", cur)
        self.occ.stop("x1", cur.generation)
        self.held.clear()                              # the daemon dies with the stop claimed on the record
        self.a.refuse_stop = "the pane would not die"
        occ = self.reboot()
        self.assertEqual(occ.chairs.verify("x1", tok), cur.generation)
        self.assertEqual(occ.chairs.claims(), {})
        self.assertTrue(self.seating.last("x1").get("stop_failed"))

    def test_a_crash_after_a_failed_stop_is_recorded_and_before_its_receipt_is_settled(self):
        """The record comes first: the row says stop_failed, the receipt is still open. The boot gives the credential
        back, and a later proven stop can never leave a vacated chair with a live token."""
        from unittest import mock
        cur = self.seated()
        tok = self.token(cur.generation)
        self.a.refuse_stop = "the pane would not die"
        with mock.patch.object(self.chairs, "restore_claim"):      # the daemon dies before the receipt is settled
            self.occ.stop("x1", cur.generation)
        self.assertIsNone(self.chairs.verify("x1", tok))
        occ = self.reboot()
        self.assertEqual(occ.chairs.verify("x1", tok), cur.generation)
        self.assertEqual(occ.chairs.claims(), {})

    def test_a_crash_after_a_proven_stop_is_recorded_and_before_its_receipt_is_settled(self):
        from unittest import mock
        cur = self.seated()
        tok = self.token(cur.generation)
        with mock.patch.object(self.chairs, "finish_claim"):
            self.occ.stop("x1", cur.generation)
        occ = self.reboot()
        self.assertIsNone(occ.chairs.verify("x1", tok), "the chair is vacated: its revocation stands")
        self.assertEqual(occ.chairs.claims(), {})

    def test_a_receipt_is_only_consumed_by_its_own_chair_and_generation(self):
        """cxc2 F1: validate before consuming. A caller naming another chair or generation leaves the receipt and its
        revoked keys exactly as they were, for their own stop to settle."""
        cur = self.seated()
        tok = self.token(cur.generation)
        claim = self.chairs.claim_stop("x1", cur.generation)
        self.assertEqual(self.chairs.restore_claim(claim, "x1", cur.generation + 1), [])
        self.chairs.finish_claim(claim, "other", cur.generation)
        self.assertIn(claim, self.chairs.claims())
        self.assertIsNone(self.chairs.verify("x1", tok))
        self.assertEqual(self.chairs.restore_claim(claim, "x1", cur.generation), ["x1.g1"])
        self.assertEqual(self.chairs.verify("x1", tok), cur.generation)

    def test_a_receipt_naming_a_key_outside_its_own_generation_is_never_consumed(self):
        cur = self.seated()
        claim = self.chairs.claim_stop("x1", cur.generation)
        self.chairs._tokens[mcp.CLAIMS][claim]["keys"]["x1.g9"] = "0" * 16    # a receipt nobody wrote
        self.assertEqual(self.chairs.restore_claim(claim, "x1", cur.generation), [])
        self.assertIn(claim, self.chairs.claims())

    def test_a_receipt_boot_cannot_settle_stays_and_is_named_in_the_room(self):
        """oc room:6344: leave it (the revocation stands) but never silently: boot writes one error event naming it."""
        cur = self.seated()
        claim = self.chairs.claim_stop("x1", cur.generation)
        self.chairs._tokens[mcp.CLAIMS][claim]["keys"]["x1.g9"] = "0" * 16
        self.chairs._save()
        occ = self.reboot()
        self.assertIn(claim, occ.chairs.claims())
        stuck = [e["meta"] for e in self.events("stop_receipt_stuck")]
        self.assertEqual([(m["claim"], m["receipt_chair"], m["error"]) for m in stuck], [(claim, "x1", True)])

    def test_a_row_naming_its_own_unusable_receipt_still_gets_it_named(self):
        """cxc2 room:6412: the stopping row names a receipt of its own chair and generation that carries a foreign key.
        It can never be consumed, so it is never owned: it stays, and boot names it exactly once."""
        cur = self.seated()
        self.occ = self.occupancy(hold=True)
        self.occ._set("x1", "current", cur)
        self.occ.stop("x1", cur.generation)
        self.held.clear()                              # the daemon dies with the stop claimed
        claim = self.seating.last("x1")["stopping"]["claim"]
        self.chairs._tokens[mcp.CLAIMS][claim]["keys"]["x1.g9"] = "0" * 16
        self.chairs._save()
        occ = self.reboot()
        self.assertIn(claim, occ.chairs.claims())
        self.assertEqual([m["claim"] for m in (e["meta"] for e in self.events("stop_receipt_stuck"))], [claim])

    def test_a_row_naming_another_generations_receipt_does_not_own_it(self):
        """cxc2 F1 on restore(): a claimed row owns its receipt only when the receipt is that row's chair and generation."""
        cur = self.seated()
        other = self.chairs.claim_stop("x1", cur.generation + 1)       # another generation's receipt
        self.seating.update("x1", stopping={"generation": cur.generation, "why": "t", "how": "stop", "claim": other})
        occ = self.reboot(hold=True)
        self.assertIsNone(occ.ref("x1").claim)
        self.assertNotIn(other, occ.chairs.claims(), "settled by its own identity, not handed to this row's stop")

    def test_a_seating_write_that_fails_rolls_the_claim_back_at_once(self):
        cur = self.seated()
        tok = self.token(cur.generation)
        real = self.seating.update

        def update(chair, **kw):
            if "stopping" in kw and kw["stopping"]:
                raise OSError("disk full")
            return real(chair, **kw)
        from unittest import mock
        with mock.patch.object(self.seating, "update", update), self.assertRaises(OSError):
            self.occ.stop("x1", cur.generation)
        self.assertEqual(self.chairs.verify("x1", tok), cur.generation)
        self.assertFalse(cur.stopping)
        self.assertEqual(self.chairs.claims(), {})

    def test_a_receipt_for_a_generation_that_is_no_longer_current_is_never_restored(self):
        cur = self.seated()
        tok = self.token(cur.generation)
        self.chairs.claim_stop("x1", cur.generation)
        self.seating.record({"chair": "x1", "session_id": "later", "generation": cur.generation + 1})
        occ = self.reboot()
        self.assertIsNone(occ.chairs.verify("x1", tok))
        self.assertEqual(occ.chairs.claims(), {})


class Route(Rig):
    """POST /api/chair/stop over HTTP: browser token, {chair, generation} exactly, and the fence's answers by status."""

    def setUp(self):
        super().setUp()
        self.srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs,
                               seating=self.seating, adapters={"x1": self.a}, occupancy=self.occ)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def post(self, body, token="browser-token"):
        req = urllib.request.Request(self.url + "/api/chair/stop", method="POST", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **({"X-Room-Token": token} if token else {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_the_route(self):
        cur = self.seated()
        g = cur.generation
        self.assertEqual(self.post({"chair": "x1", "generation": g}, token=None)[0], 403)
        self.assertEqual(self.post({"chair": "x1"})[0], 400)
        self.assertEqual(self.post({"chair": "x1", "generation": "1"})[0], 400)
        self.assertEqual(self.post({"chair": "nobody", "generation": g})[0], 404)
        self.assertEqual(self.post({"chair": "x1", "generation": g + 1})[0], 409)
        self.assertTrue(cur.handle.alive, "nothing stopped before the right request")
        self.assertEqual(self.post({"chair": "x1", "generation": g}), (200, {"stopping": g}))
        self.assertFalse(cur.handle.alive)
        status, body = self.post({"chair": "x1", "generation": g})
        self.assertEqual(status, 409)
        self.assertIn("no occupant", body["detail"])


if __name__ == "__main__":
    unittest.main()
