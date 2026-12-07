"""P51 B1: the seat registry's team surfaces. The `team` seat op, `add` with a team, the membership rule on every op that
leaves a chair set, and the team record's writer (Seats.team_record). Fixtures are test_seatreg's: oc and cc1 on the room's
arc, orch2 (OC) and engi2 (ENG) on PROJECT_B."""
import json

from room import arcid, config, roomconfig, seatreg, teams
from room.tests.test_seatreg import Base


class TeamBase(Base):
    def setUp(self):
        super().setUp()
        repo = self.tmp / "project_b"
        repo.mkdir()
        arcid.create("PROJECT_B", "Project B", repo_root=str(repo))
        self.seats.apply("jake", "add", {"name": "orch2", "vendor": "claude", "roles": ["OC"], "arc": "PROJECT_B"})
        self.seats.apply("jake", "add", {"name": "engi2", "vendor": "claude", "roles": ["ENG"], "arc": "PROJECT_B"})
        self.seats.apply("jake", "add", {"name": "engi4", "vendor": "claude", "roles": ["ENG"]})
        self.seats.team_record("jake", "create", {"team": "alpha", "label": "Alpha", "assignment": "room-arc work"})
        self.seats.team_record("jake", "create", {"team": "beta", "label": "Beta", "assignment": "B work", "arc": "PROJECT_B"})
        self.rows.clear()

    def stored(self):
        return teams.load(teams.path(self.path))

    def disk(self, name):
        return json.loads(self.path.read_text(encoding="utf-8"))["chairs"][name]

    def team_refused(self, by, op, req, status, word):
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.team_record(by, op, req)
        self.assertEqual(cm.exception.status, status, cm.exception.detail)
        self.assertIn(word, cm.exception.detail)


class TeamSeatOp(TeamBase):
    def test_an_oc_puts_a_seat_on_a_team_and_the_echo_is_the_stored_row(self):
        echo = self.seats.apply("oc", "team", {"name": "engi4", "team": "alpha"})
        self.assertEqual(echo["chair"]["team"], "alpha")
        self.assertEqual(self.disk("engi4")["team"], "alpha")
        self.assertEqual(roomconfig.current().chairs["engi4"].team, "alpha")
        to, body, meta = self.rows[-1]
        self.assertEqual((to, meta["event"], meta["old"], meta["new"]), (["engi4"], "seat_team", None, "alpha"))

    def test_null_takes_the_seat_off_and_its_row_is_what_it_was_before_teams(self):
        self.seats.apply("oc", "team", {"name": "engi4", "team": "alpha"})
        echo = self.seats.apply("oc", "team", {"name": "engi4", "team": None})
        self.assertNotIn("team", echo["chair"])
        self.assertNotIn("team", self.disk("engi4"))
        self.assertIsNone(roomconfig.current().chairs["engi4"].team)

    def test_an_unhandled_key_a_missing_team_and_a_bad_id_are_refused_by_name(self):
        before = self.disk("engi4")
        self.refused("oc", "team", {"name": "engi4", "team": "alpha", "lead": "x"}, 400, "does not take ['lead']")
        self.refused("oc", "team", {"name": "engi4"}, 400, "needs team")
        self.refused("oc", "team", {"name": "engi4", "team": "Alpha"}, 400, "team must be a team id")
        self.assertEqual(self.disk("engi4"), before)

    def test_an_unknown_team_and_a_team_on_another_arc_are_refused_and_nothing_changes(self):
        before = self.disk("engi4")
        self.refused("oc", "team", {"name": "engi4", "team": "gone"}, 409, "does not exist")
        self.refused("jake", "team", {"name": "engi4", "team": "beta"}, 409, "never spans arcs")
        self.assertEqual(self.disk("engi4"), before)
        self.assertIsNone(roomconfig.current().chairs["engi4"].team)

    def test_a_seat_that_is_not_eng_or_lead_cannot_join_whoever_asks(self):
        for by in ("jake", "oc"):               # cc1 holds ENG + DESK; DESK is an OC-managed role, so the rule, not authority, refuses
            with self.subTest(by=by):
                self.refused(by, "team", {"name": "cc1", "team": "alpha"}, 409, "only ENG/LEAD seats are on a team")
        self.assertIsNone(roomconfig.current().chairs["cc1"].team)

    def test_a_foreign_arc_oc_cannot_set_a_team_and_a_non_oc_chair_cannot_either(self):
        self.refused("orch2", "team", {"name": "engi4", "team": "alpha"}, 403, "manages seats on PROJECT_B only")
        self.refused("engi4", "team", {"name": "engi4", "team": "alpha"}, 403, "holds no OC")

    def test_an_add_takes_a_team_and_refuses_an_unknown_one_with_no_seat_made(self):
        echo = self.seats.apply("oc", "add", {"name": "engi5", "vendor": "claude", "roles": ["ENG"], "team": "alpha"})
        self.assertEqual(echo["chair"]["team"], "alpha")
        self.assertEqual(self.disk("engi5")["team"], "alpha")
        self.refused("oc", "add", {"name": "engi6", "vendor": "claude", "roles": ["ENG"], "team": "gone"}, 409, "does not exist")
        self.assertNotIn("engi6", self.on_disk())

    def test_a_roles_change_that_would_leave_a_non_member_role_on_a_team_is_refused(self):
        self.seats.apply("oc", "team", {"name": "engi4", "team": "alpha"})
        self.refused("jake", "roles", {"name": "engi4", "roles": ["ENG", "VAL"]}, 409, "only ENG/LEAD seats are on a team")
        self.assertEqual(roomconfig.current().chairs["engi4"].roles, ("ENG",))
        self.seats.apply("oc", "team", {"name": "engi4", "team": None})
        self.seats.apply("jake", "roles", {"name": "engi4", "roles": ["ENG", "VAL"]})            # off the team, it is free

    def test_a_removal_leaves_the_team_standing_with_no_seats_which_is_legal(self):
        self.seats.apply("oc", "team", {"name": "engi4", "team": "alpha"})
        self.seats.apply("oc", "remove", {"name": "engi4"})
        self.assertIn("alpha", self.stored())                                 # the team outlives its last seat
        self.assertEqual(roomconfig.current().team_holders("alpha"), ())

    def test_a_team_record_that_will_not_read_stops_a_seat_change_and_nothing_is_written(self):
        before = self.on_disk()
        teams_file = teams.path(self.path)
        with open(teams_file, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.refused("oc", "mods", {"name": "engi4", "mods": True}, 500, "will not read")
        self.assertEqual(self.on_disk(), before)
        self.assertFalse(roomconfig.current().chairs["engi4"].mods)

    def test_a_seat_with_no_team_keeps_the_registry_row_it_always_had(self):
        self.assertNotIn("team", self.disk("engi4"))


class TeamRecord(TeamBase):
    def test_create_echoes_the_stored_row_on_the_callers_arc_and_logs_it(self):
        echo = self.seats.team_record("oc", "create", {"team": "gamma", "label": "Gamma", "assignment": "More", "orch_ref": "room:7"})
        self.assertEqual(echo["row"], self.stored()["gamma"])
        self.assertEqual(echo["row"], {"label": "Gamma", "assignment": "More", "orch_ref": "room:7", "arc": config.ROOM_ARC})
        self.assertEqual(echo["members"], [])
        self.assertEqual((self.rows[-1][2]["event"], self.rows[-1][2]["team"]), ("team_create", "gamma"))

    def test_an_oc_keeps_teams_on_its_own_arc_only(self):
        self.team_refused("oc", "create", {"team": "gamma", "label": "G", "assignment": "A", "arc": "PROJECT_B"}, 403, "keeps teams on")
        self.team_refused("orch2", "update", {"team": "alpha", "label": "X"}, 403, "keeps teams on")
        self.team_refused("orch2", "remove", {"team": "alpha"}, 403, "keeps teams on")
        self.assertEqual(self.seats.team_record("orch2", "create", {"team": "delta", "label": "D", "assignment": "A"})["row"]["arc"], "PROJECT_B")
        self.team_refused("engi4", "show", {"team": "alpha"}, 403, "holds no OC")
        self.team_refused(seatreg.STEWARD, "create", {"team": "gamma", "label": "G", "assignment": "A"}, 403, "holds no OC")
        self.assertNotIn("gamma", self.stored())

    def test_create_refuses_a_duplicate_a_bad_id_an_unhandled_key_and_an_arc_with_no_project(self):
        self.team_refused("oc", "create", {"team": "alpha", "label": "G", "assignment": "A"}, 409, "already exists")
        self.team_refused("oc", "create", {"team": "Gamma", "label": "G", "assignment": "A"}, 400, "a team id is")
        self.team_refused("oc", "create", {"team": "gamma", "label": "G", "assignment": "A", "lead": "x"}, 400, "does not take ['lead']")
        self.team_refused("oc", "create", {"team": "gamma", "label": "G"}, 400, "needs ['assignment']")
        self.team_refused("jake", "create", {"team": "gamma", "label": "G", "assignment": "A", "arc": "NO_SUCH_ARC"}, 400, "no Project record")
        self.assertEqual(sorted(self.stored()), ["alpha", "beta"])

    def test_update_changes_text_never_the_arc_and_needs_a_field(self):
        echo = self.seats.team_record("oc", "update", {"team": "alpha", "assignment": "new work"})
        self.assertEqual(echo["row"], self.stored()["alpha"])
        self.assertEqual((echo["row"]["assignment"], echo["row"]["label"], echo["row"]["arc"]), ("new work", "Alpha", config.ROOM_ARC))
        self.team_refused("oc", "update", {"team": "alpha", "arc": "PROJECT_B"}, 400, "a team's arc never changes")
        self.team_refused("oc", "update", {"team": "alpha"}, 400, "needs one of")
        self.team_refused("oc", "update", {"team": "ghost", "label": "x"}, 404, "no team")

    def test_remove_is_refused_while_a_seat_carries_the_team_then_goes(self):
        self.seats.apply("oc", "team", {"name": "engi4", "team": "alpha"})
        self.team_refused("oc", "remove", {"team": "alpha"}, 409, "still has seats, ['engi4']")
        self.assertIn("alpha", self.stored())
        self.seats.apply("oc", "team", {"name": "engi4", "team": None})
        echo = self.seats.team_record("oc", "remove", {"team": "alpha"})
        self.assertIsNone(echo["row"])
        self.assertNotIn("alpha", self.stored())

    def test_show_one_and_the_list_are_scoped_to_the_callers_arc_but_the_owner_sees_all(self):
        self.seats.apply("oc", "team", {"name": "engi4", "team": "alpha"})
        one = self.seats.team_record("oc", "show", {"team": "alpha"})
        self.assertEqual((one["row"], one["members"]), (self.stored()["alpha"], ["engi4"]))
        self.assertEqual(sorted(self.seats.team_record("oc", "show", {})["teams"]), ["alpha"])
        self.assertEqual(sorted(self.seats.team_record("orch2", "show", {})["teams"]), ["beta"])
        self.assertEqual(sorted(self.seats.team_record("jake", "show", {})["teams"]), ["alpha", "beta"])
        self.team_refused("orch2", "show", {"team": "alpha"}, 403, "keeps teams on")

    def test_an_unknown_op_and_a_non_object_are_refused(self):
        self.team_refused("oc", "rename", {"team": "alpha"}, 400, "team op must be one of")
        self.team_refused("oc", "create", ["alpha"], 400, "takes an object")
