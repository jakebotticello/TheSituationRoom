"""P51 B1: a seat's `team` field, the one membership rule (roomconfig.check_teams) and the team record file (room/teams.py)."""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, roomconfig, teams
from room.roomconfig import Chair, RoomConfigError


def chair(**kw):
    return Chair(**{"vendor": "claude", "roles": ("ENG",), **kw})


def row(arc=config.ROOM_ARC, **kw):
    return {"label": "Alpha", "assignment": "Do the thing", "orch_ref": None, "arc": arc, **kw}


class TeamField(unittest.TestCase):
    def test_a_team_id_is_parsed_by_its_grammar_and_null_means_none(self):
        base = {"vendor": "claude", "roles": ["ENG"]}
        self.assertEqual(roomconfig.parse_chair("engi2", {**base, "team": "alpha"}).team, "alpha")
        self.assertIsNone(roomconfig.parse_chair("engi2", {**base, "team": None}).team)
        self.assertIsNone(roomconfig.parse_chair("engi2", base).team)
        for bad in ("Alpha", "1a", "a" * 17, "a-b", "", 5, ["alpha"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(RoomConfigError, "team must be a team id"):
                roomconfig.parse_chair("engi2", {**base, "team": bad})

    def test_team_is_a_chair_key_and_the_row_round_trips(self):
        self.assertIn("team", roomconfig.CHAIR_KEYS)
        c = roomconfig.parse_chair("engi2", {"vendor": "claude", "roles": ["ENG"], "team": "alpha"})
        self.assertEqual(roomconfig.chair_row(c)["team"], "alpha")
        self.assertEqual(roomconfig.parse_chair("engi2", roomconfig.chair_row(c)), c)

    def test_a_seat_with_no_team_keeps_the_row_it_always_had(self):
        c = roomconfig.parse_chair("engi2", {"vendor": "claude", "roles": ["ENG"]})
        self.assertNotIn("team", roomconfig.chair_row(c))

    def test_team_holders_are_one_teams_seats_on_one_arc_sorted(self):
        cfg = roomconfig.RoomConfig(chairs={"b": chair(team="alpha"), "a": chair(team="alpha"), "c": chair(team="beta"),
                                            "d": chair(), "e": chair(team="alpha", arc="PROJECT_B")})
        self.assertEqual(cfg.team_holders("alpha"), ("a", "b"))
        self.assertEqual(cfg.team_holders("alpha", "PROJECT_B"), ("e",))
        self.assertEqual(cfg.team_holders("alpha", "*"), ("a", "b", "e"))
        self.assertEqual(cfg.team_holders("nobody"), ())


class CheckTeams(unittest.TestCase):
    TEAMS = {"alpha": row(), "beta": row(arc="PROJECT_B")}

    def test_members_of_an_existing_team_on_their_own_arc_pass_with_or_without_a_lead(self):
        roomconfig.check_teams({"lead": chair(roles=("LEAD",), team="alpha"), "e1": chair(team="alpha"), "e2": chair(team="alpha"),
                                "free": chair(), "b1": chair(team="beta", arc="PROJECT_B")}, self.TEAMS)
        roomconfig.check_teams({"e1": chair(team="alpha")}, self.TEAMS)          # zero LEAD is legal
        roomconfig.check_teams({}, {})

    def test_an_unknown_team_is_refused_by_name(self):
        with self.assertRaisesRegex(RoomConfigError, r"engi2 is on team 'gone', which does not exist"):
            roomconfig.check_teams({"engi2": chair(team="gone")}, self.TEAMS)

    def test_a_team_never_spans_arcs(self):
        with self.assertRaisesRegex(RoomConfigError, "never spans arcs"):
            roomconfig.check_teams({"engi2": chair(team="beta")}, self.TEAMS)            # a room-arc seat on PROJECT_B's team
        with self.assertRaisesRegex(RoomConfigError, "never spans arcs"):
            roomconfig.check_teams({"engi2": chair(team="alpha", arc="PROJECT_B")}, self.TEAMS)

    def test_only_eng_and_lead_seats_are_members(self):
        for roles in (("DESK",), ("ENG", "DESK"), ("OC",), ()):
            with self.subTest(roles=roles), self.assertRaisesRegex(RoomConfigError, "only ENG/LEAD seats are on a team"):
                roomconfig.check_teams({"x": chair(roles=roles, team="alpha")}, self.TEAMS)

    def test_a_second_lead_on_a_team_is_refused_but_leads_of_two_teams_pass(self):
        with self.assertRaisesRegex(RoomConfigError, "two LEADs"):
            roomconfig.check_teams({"l1": chair(roles=("LEAD",), team="alpha"), "l2": chair(roles=("LEAD",), team="alpha")}, self.TEAMS)
        roomconfig.check_teams({"l1": chair(roles=("LEAD",), team="alpha"),
                                "l2": chair(roles=("LEAD",), team="beta", arc="PROJECT_B")}, self.TEAMS)


class TeamFile(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.file = str(pathlib.Path(self._tmp.name) / "teams.json")

    def test_the_file_sits_beside_the_seat_registry(self):
        self.assertEqual(pathlib.Path(teams.path("C:/x/state/seats.json")), pathlib.Path("C:/x/state/teams.json"))

    def test_a_missing_file_is_no_teams_and_a_saved_record_reads_back_whole(self):
        self.assertEqual(teams.load(self.file), {})
        teams.save(self.file, {"alpha": row(), "beta": row(arc="PROJECT_B", orch_ref="room:9")})
        self.assertEqual(teams.load(self.file), {"alpha": row(), "beta": row(arc="PROJECT_B", orch_ref="room:9")})

    def test_a_file_that_will_not_read_raises_and_never_reads_as_no_teams(self):
        pathlib.Path(self.file).write_text("{not json", encoding="utf-8")
        with self.assertRaisesRegex(teams.TeamError, "will not read"):
            teams.load(self.file)
        pathlib.Path(self.file).write_text(json.dumps({"nope": {}}), encoding="utf-8")
        with self.assertRaisesRegex(teams.TeamError, "no teams table"):
            teams.load(self.file)

    def test_only_an_absent_file_is_no_teams_any_other_read_error_refuses(self):
        """f-r F1: a stat or read error (access denied, a sharing violation) must not read as an empty record a create would overwrite."""
        pathlib.Path(self.file).write_text(json.dumps({"teams": {"alpha": row()}}), encoding="utf-8")
        for error in (PermissionError("denied"), OSError("sharing violation")):
            with self.subTest(error=error), mock.patch("room.teams.jsonstore.load", side_effect=error):
                with self.assertRaisesRegex(teams.TeamError, "will not read"):
                    teams.load(self.file)
        with mock.patch("room.teams.jsonstore.load", side_effect=FileNotFoundError("gone")):
            self.assertEqual(teams.load(self.file), {})

    def test_a_stored_row_must_carry_every_key_and_a_whole_check_requires_them_all(self):
        """f-r F2 + F5: a stored row without orch_ref is refused, never defaulted, so a stored-row echo is the file."""
        short = {k: v for k, v in row().items() if k != "orch_ref"}
        pathlib.Path(self.file).write_text(json.dumps({"teams": {"alpha": short}}), encoding="utf-8")
        with self.assertRaisesRegex(teams.TeamError, r"needs \['orch_ref'\]"):
            teams.load(self.file)
        with self.assertRaisesRegex(teams.TeamError, r"needs \['orch_ref', 'arc'\]"):
            teams.check_fields({"label": "x", "assignment": "y"}, "t", whole=True)
        self.assertEqual(teams.check_fields(row(), "t", whole=True), row())

    def test_the_file_shape_in_the_docstring_is_the_one_load_reads(self):
        """f-r F7: a repair that follows the module doc must be accepted."""
        self.assertIn('{"teams": {team id:', teams.__doc__)
        pathlib.Path(self.file).write_text(json.dumps({"teams": {"alpha": row()}}), encoding="utf-8")
        self.assertEqual(teams.load(self.file), {"alpha": row()})

    def test_a_stored_row_with_an_unknown_key_or_a_bad_id_is_refused_by_name(self):
        pathlib.Path(self.file).write_text(json.dumps({"teams": {"alpha": {**row(), "lead": "x"}}}), encoding="utf-8")
        with self.assertRaisesRegex(teams.TeamError, r"does not take \['lead'\]"):
            teams.load(self.file)
        pathlib.Path(self.file).write_text(json.dumps({"teams": {"Alpha": row()}}), encoding="utf-8")
        with self.assertRaisesRegex(teams.TeamError, "a team id is"):
            teams.load(self.file)

    def test_fields_are_validated_and_the_arc_is_not_editable(self):
        self.assertEqual(teams.check_fields({"label": "x"}, "t", whole=False), {"label": "x"})
        self.assertEqual(teams.check_fields({"orch_ref": None}, "t", whole=False), {"orch_ref": None})
        with self.assertRaisesRegex(teams.TeamError, r"does not take \['arc'\].*arc never changes"):
            teams.check_fields({"arc": "PROJECT_B"}, "t", whole=False)
        for bad in ({"label": ""}, {"label": " "}, {"label": 5}, {"assignment": "x" * 2001}, {"orch_ref": 5}):
            with self.subTest(bad=bad), self.assertRaisesRegex(teams.TeamError, "nonempty string"):
                teams.check_fields(bad, "t", whole=False)
        with self.assertRaisesRegex(teams.TeamError, "needs"):
            teams.check_fields({"arc": config.ROOM_ARC}, "t", whole=True)


if __name__ == "__main__":
    unittest.main()
