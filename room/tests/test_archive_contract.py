"""orch#163 steps 2-3 for the pilot name `ran` (REV 670083; orch GO 670128): what must stay true before any `ran` row can leave
room.db. `ran` is the one allowlist name with no fold (eviction.CAPPED), so the fold-equivalence check is these pins; the reader
contract is the table in _scratch/engi4/orch163_archive_design.md section 9, and the source scan below is its tripwire.
It reads no room state.

    python -m unittest room.tests.test_archive_contract
"""
import pathlib
import re
import tempfile
import unittest
from unittest import mock

from room import agenthours, arcid, db, eviction, roomconfig
from room.store import Store

ROOM = pathlib.Path(db.__file__).parent
ARC = "HARNESS_tsar"
# Every production module that spells the string "ran", and why it is not a reader of `ran` rows. A new module on this list's
# complement reads or writes the name: it must be added to the contract table before the archive may move `ran`.
NAMES_RAN = {
    "approve.py": "the writer of the `ran` row, and the in-memory `_seen[...]['ran']` flag the instrument counts",
    "archive_cold.py": "the offline archiver: its EVENT constant names the rows it moves",
    "eviction.py": "CAPPED: hot cap, no fold",
    "mcp.py": "an outcome string of a git op answer, not an event name",
    "seatedhours.py": "a READER: a `ran` row is one signal of Agent Hours (P54-3). seatedcard.py's saved totals keep what was read; "
                      "a rebuild from the first row would not see moved rows",
    "steward_gitops.py": "RAN, an outcome constant, not an event name",
}


class _Store:
    def upsert_event(self, event):
        pass


class RanHasNoFold(unittest.TestCase):
    def test_no_fold_is_fed_by_ran_and_it_is_capped(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)                     # registered first, so it runs after the log closes
        log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(log.close)
        store = Store()
        with mock.patch("room.steward.is_steward_room", return_value=False):
            eviction.register(store, log)
        self.assertNotIn(("event", "ran"), store._eager_keys)
        self.assertEqual(store._evict[("event", "ran")], (eviction.CAP, eviction.HYSTERESIS))
        self.assertIn("ran", eviction.CAPPED)
        self.assertNotIn("ran", [event for _, event, _ in eviction.PLAN])


class RanReaders(unittest.TestCase):
    def test_only_the_known_modules_spell_ran(self):
        found = {p.name for p in ROOM.glob("*.py") if re.search(r"""["']ran["']""", p.read_text(encoding="utf-8"))}
        self.assertEqual(found, set(NAMES_RAN))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = ["2026-01-01T00:00:00Z"]              # set per row, so a history with `ran` rows keeps the same timestamps
        clock = mock.patch.object(db, "utc_now", side_effect=lambda: self.now[0])
        clock.start()
        self.addCleanup(clock.stop)
        cfg = roomconfig.RoomConfig(chairs={"cc1": roomconfig.Chair(vendor="claude")})
        current = roomconfig.current
        roomconfig.current = lambda: cfg
        self.addCleanup(setattr, roomconfig, "current", current)

    def tracker(self, name, with_ran):
        """Agent Hours over one history, the `ran` rows present or absent; agenthours.Tracker is the one generic walker that
        reads every system row with a chair (Log.hour_events), so it is the reader whose answer could move."""
        root = pathlib.Path(self.tmp.name) / name
        root.mkdir()
        log = db.Log(root / "room.db")
        self.addCleanup(log.close)
        def record(at, event, **meta):
            self.now[0] = at
            db.record(log, _Store(), frm="room", to=["cc1"], kind="system", arc=ARC, body=event,
                      meta={"chair": "cc1", "event": event, **meta})
        record("2026-01-01T01:00:00Z", "spawn", generation=1, action="spawn")
        if with_ran:
            record("2026-01-01T01:30:00Z", "ran", tool="Bash", rung="L2", decision="allow", tool_use_id="u1")
        record("2026-01-01T02:00:00Z", "spawn", generation=2, action="spawn", predecessor=1)
        if with_ran:
            record("2026-01-01T02:30:00Z", "ran", tool="Bash", rung="L2", decision="allow", tool_use_id="u2")
        record("2026-01-01T03:00:00Z", "occupant_vacated", generation=2)
        t = agenthours.Tracker(log, root / "arc_identity.json")
        return t, arcid.load(root / "arc_identity.json")[ARC]

    def test_agent_hours_do_not_depend_on_ran_rows_below_the_newest_row(self):
        with_ran, saved_with = self.tracker("with", True)
        without, saved_without = self.tracker("without", False)
        self.assertEqual(with_ran.totals, without.totals)
        self.assertEqual(with_ran.starts, without.starts)
        self.assertEqual(with_ran.closed, without.closed)
        self.assertGreater(saved_without["agent_hours"]["claude"], 0, "the control must have credited hours")
        self.assertEqual(saved_with["agent_hours"], saved_without["agent_hours"])


if __name__ == "__main__":
    unittest.main()
