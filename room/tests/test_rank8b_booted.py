"""P55-3 rank 8, slice B: `booted` events may leave memory, behind one fold (projections._Booted). Its four readers
(bridge.unread, the Steward's seating and anchor reads, handoff evidence) answer from a Store that evicted them as they do
from one that keeps every event, a resumed generation that acked twice included.

    python -m unittest room.tests.test_rank8b_booted
"""
import unittest

from room import bridge, db, handoff_status, steward_export as ex
from room.store import Store
from room.tests.test_rank8_cap import capped
from room.tests.test_steward_export import ARC, Base

SINCE = 1.0          # a mail floor before every row (0 is "not seated")


class BootedEvicted(Base):
    def setUp(self):
        super().setUp()
        capped(self.store, self.log)
        self.whole = Store()                                        # the uncapped control, fed the same events
        self.whole.roster = self.store.roster = [{"chair": c, "arc": ARC, "state": "idle", "generation": g}
                                                 for c, g in (("oc", 3), ("eng", 2))]
        self.released = [self.booted("oc", g, doc) for g, doc in ((2, "old.md"), (3, "first.md"), (3, "resumed.md"))]
        self.booted("oc", 2, "late.md")                             # logged after, an older generation: never the newest
        self.released.append(self.booted("eng", 1, "eng.md"))
        self.refused = self.record(frm="eng", to=["room"], kind="say", arc=ARC, body="booted tsar 5 refused")
        self.booted("other", 1, "x.md")                             # the room's newest row stays hot; all before it leave
        self.assertEqual(len([e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == "booted"]), 1)
        self.finals = [self.record(frm="oc", to=["jake"], kind="say", arc=ARC, body=f"final {n}",
                                   meta={"event": "final_response"})["id"] for n in range(2)]
        self.assertNotIn(self.finals[0], self.store.events)         # the other cold kind of handoff evidence

    def record(self, **kw):
        ev = db.record(self.log, self.store, **kw)
        self.whole.upsert_event(ev)
        return ev

    def booted(self, chair, generation, doc):
        say = self.record(frm=chair, to=["room"], kind="say", arc=ARC, body=f"booted tsar 5 {doc}")
        self.record(frm="room", to=[chair], kind="system", arc=ARC, body=f"{chair} booted",
                    meta={"event": "booted", "chair": chair, "generation": generation, "ack": say["id"],
                          "docs": [{"name": doc, "mode": "read"}]})
        return say["id"]

    def both(self, read):
        got, want = read(self.store), read(self.whole)
        self.assertEqual(got, want)
        return got

    def test_released_acks_stay_off_the_inbox_and_the_refused_one_stays_on_it(self):
        got = self.both(lambda s: [e["id"] for e in bridge.unread(s, "eng", SINCE)])
        self.assertFalse(set(self.released) & set(got))
        got = self.both(lambda s: [e["id"] for e in bridge.unread(s, "oc", SINCE)])
        self.assertIn(self.refused["id"], got)

    def test_seating_reads_booted_for_the_current_generation(self):
        got = self.both(lambda s: {r["chair"]: r["booted"] for r in ex.state(s, ARC)["seating"]})
        self.assertEqual(got, {"oc": True, "eng": False})           # eng acked generation 1, sits at 2

    def test_the_anchor_read_serves_the_resumed_generations_newer_ack(self):
        read = lambda **params: self.both(lambda s: ex.read(s, ARC, {"kind": "anchor", "params": params}))
        self.assertEqual((read()["generation"], [d["name"] for d in read()["docs"]]), (3, ["resumed.md"]))
        self.assertEqual([d["name"] for d in read(chair="eng")["docs"]], ["eng.md"])

    def test_handoff_evidence_holds_every_evicted_booted_and_final_response_row(self):
        got = self.both(lambda s: {e["id"]: e["meta"] for e in handoff_status.evidence(s, ARC)})
        self.assertEqual(len(got), 8)                               # six booted, two final_response
        self.assertLessEqual(set(self.finals), set(got))


if __name__ == "__main__":
    unittest.main()
