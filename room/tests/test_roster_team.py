"""P51 B4: the roster row's team fields (display only): team, team_label, lead (seats.annotate) and the keys `status` carries
(mcp.roster_view).

    python -m unittest room.tests.test_roster_team
"""
import os
import tempfile
import threading
import unittest
from unittest import mock

from room import roomconfig, seats, teams
from room.mcp import roster_view

CFG = roomconfig.parse('''
[chairs.oc]
vendor = "claude"
roles = ["OC"]

[chairs.lead1]
vendor = "claude"
roles = ["LEAD"]
team = "alpha"

[chairs.eng_cc1]
vendor = "claude"
roles = ["ENG"]
team = "alpha"

[chairs.eng_cc2]
vendor = "claude"
roles = ["ENG"]
team = "beta"

[chairs.eng_cc3]
vendor = "claude"
roles = ["ENG"]
''')
NO_TEAMS = roomconfig.parse('''
[chairs.eng_cc1]
vendor = "claude"
roles = ["ENG"]
''')
ROWS = [{"origin": "room", "chair": c, "vendor": "claude", "state": "idle", "session_id": "s-" + c}
        for c in ("oc", "lead1", "eng_cc1", "eng_cc2", "eng_cc3")]


class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.events = {}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = os.path.join(tmp.name, "teams.json")
        patch = mock.patch.object(teams, "path", return_value=self.file)
        patch.start()
        self.addCleanup(patch.stop)

    def put(self):
        teams.save(self.file, {"alpha": {"label": "Routing", "assignment": "x", "orch_ref": None, "arc": "A"},
                               "beta": {"label": "Roster", "assignment": "y", "orch_ref": None, "arc": "A"}})

    def run_rows(self, cfg=CFG, rows=ROWS):
        return {r["chair"]: r for r in seats.annotate([dict(r) for r in rows], Store(), cfg, {}, 0)}


class Fields(Base):
    def test_members_carry_the_label_and_their_teams_lead(self):
        self.put()
        out = self.run_rows()
        for chair in ("lead1", "eng_cc1"):
            self.assertEqual((out[chair]["team"], out[chair]["team_label"], out[chair]["lead"]), ("alpha", "Routing", "lead1"), chair)

    def test_a_team_with_no_lead_has_lead_none(self):
        self.put()
        row = self.run_rows()["eng_cc2"]
        self.assertEqual((row["team"], row["team_label"], row["lead"]), ("beta", "Roster", None))

    def test_a_seat_on_no_team_has_none_of_the_three(self):
        self.put()
        out = self.run_rows()
        for chair in ("oc", "eng_cc3"):
            self.assertEqual((out[chair]["team"], out[chair]["team_label"], out[chair]["lead"]), (None, None, None), chair)

    def test_a_record_that_will_not_read_leaves_the_id_as_the_label(self):
        with open(self.file, "w", encoding="utf-8") as f:
            f.write("{not json")
        row = self.run_rows()["eng_cc1"]
        self.assertEqual((row["team"], row["team_label"], row["lead"]), ("alpha", "alpha", "lead1"))

    def test_no_seat_on_a_team_never_reads_the_record(self):
        with mock.patch.object(teams, "load", side_effect=AssertionError("read the record")):
            row = self.run_rows(NO_TEAMS, ROWS[2:3])["eng_cc1"]
        self.assertEqual((row["team"], row["team_label"], row["lead"]), (None, None, None))


class Status(Base):
    def test_status_rows_carry_the_three_keys(self):
        self.put()
        rows = list(self.run_rows().values())
        shown, _ = roster_view(mock.Mock(roster=rows))
        by = {r["chair"]: r for r in shown}
        self.assertEqual((by["eng_cc1"]["team"], by["eng_cc1"]["team_label"], by["eng_cc1"]["lead"]), ("alpha", "Routing", "lead1"))
        self.assertEqual(by["eng_cc3"]["team"], None)


if __name__ == "__main__":
    unittest.main()
