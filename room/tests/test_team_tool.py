"""P51 B2: the `team` tool, the OC-only door to Seats.team_record. Fixtures are test_team_seat_op's: oc and cc1 on the room's
arc, orch2 (OC) and engi2 (ENG) on PROJECT_B, teams alpha (room arc) and beta (PROJECT_B)."""
from room import db, mcp, roomconfig, seatreg, teams
from room.occupancy import Principal
from room.store import Store
from room.tests import test_team_seat_op as base


class TeamTool(base.TeamBase):
    def setUp(self):
        super().setUp()
        self.store = Store()
        self.log = db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        self.room.seats = self.seats

    def call(self, who, args):
        return mcp.handle(self.room, who, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "team", "arguments": args}})["result"]

    def refused(self, who, args, word):
        r = self.call(who, args)
        self.assertTrue(r["isError"], r)
        self.assertIn(word, r["content"][0]["text"])

    def test_create_and_update_echo_the_stored_row_for_the_calling_oc(self):
        r = self.call("oc", {"op": "create", "team": "gamma", "label": "Gamma", "assignment": "Build it"})
        self.assertFalse(r["isError"], r)
        self.assertEqual((r["structuredContent"]["by"], r["structuredContent"]["row"]), ("oc", self.stored()["gamma"]))
        r = self.call("oc", {"op": "update", "team": "gamma", "assignment": "Build it twice", "orch_ref": "room:5"})
        self.assertFalse(r["isError"], r)
        self.assertEqual(r["structuredContent"]["row"], self.stored()["gamma"])
        self.assertEqual((self.stored()["gamma"]["assignment"], self.stored()["gamma"]["orch_ref"]), ("Build it twice", "room:5"))

    def test_an_unhandled_key_is_refused_by_name_and_the_tool_has_no_arc_to_set_or_change(self):
        self.refused("oc", {"op": "create", "team": "gamma", "label": "G", "assignment": "A", "lead": "x"}, "does not take ['lead']")
        self.refused("oc", {"op": "update", "team": "alpha", "arc": "PROJECT_B"}, "does not take ['arc']")
        self.refused("oc", {"op": "create", "team": "gamma", "label": "G", "assignment": "A", "arc": "PROJECT_B"}, "does not take ['arc']")
        self.refused("oc", {"op": "show", "team": "alpha", "label": "x"}, "does not take ['label']")
        self.assertNotIn("gamma", self.stored())

    def test_remove_is_refused_while_a_seat_is_on_the_team_then_goes(self):
        self.seats.apply("oc", "add", {"name": "engi5", "vendor": "claude", "roles": ["ENG"], "team": "alpha"})
        self.refused("oc", {"op": "remove", "team": "alpha"}, "still has seats, ['engi5']")
        self.assertIn("alpha", self.stored())
        self.seats.apply("oc", "team", {"name": "engi5", "team": None})
        self.assertFalse(self.call("oc", {"op": "remove", "team": "alpha"})["isError"])
        self.assertNotIn("alpha", self.stored())

    def test_only_the_current_oc_on_the_teams_own_arc_uses_it(self):
        self.refused("cc1", {"op": "show"}, "holds no OC")
        self.refused("orch2", {"op": "update", "team": "alpha", "label": "X"}, "keeps teams on")
        self.assertEqual(self.call("orch2", {"op": "create", "team": "gamma", "label": "G", "assignment": "A"})["structuredContent"]["row"]["arc"],
                         "PROJECT_B")                                                     # a create lands on the caller's own arc
        with self.assertRaises(mcp.ToolError):
            self.room.call(Principal("oc", 3, "prev"), "team", {"op": "show"})          # a predecessor's lease does not cover it
        self.assertEqual(sorted(self.stored()), ["alpha", "beta", "gamma"])
        self.assertEqual(self.stored()["alpha"]["label"], "Alpha")

    def test_show_is_scoped_to_the_callers_arc(self):
        self.assertEqual(sorted(self.call("oc", {"op": "show"})["structuredContent"]["teams"]), ["alpha"])
        self.assertEqual(sorted(self.call("orch2", {"op": "show"})["structuredContent"]["teams"]), ["beta"])

    def test_a_lead_keeps_its_team_across_a_registry_reread_which_is_what_a_handoff_leaves(self):
        """P51-3: membership is the chair row's, so the successor occupant of the same chair is on the same team."""
        self.seats.apply("oc", "add", {"name": "lead", "vendor": "claude", "roles": ["LEAD"], "team": "alpha"})
        self.seats.apply("oc", "add", {"name": "engi5", "vendor": "claude", "roles": ["ENG"], "team": "alpha"})
        seen = self.call("oc", {"op": "show", "team": "alpha"})["structuredContent"]
        self.assertEqual(seen["members"], ["engi5", "lead"])
        cfg, _ = seatreg.boot(self.toml, self.path)
        self.assertEqual((cfg.chairs["lead"].team, cfg.team_holders("alpha")), ("alpha", ("engi5", "lead")))
        self.refused("oc", {"op": "remove", "team": "alpha"}, "still has seats")
        self.assertEqual(roomconfig.current().team_holders("alpha"), ("engi5", "lead"))
        self.assertIn("alpha", teams.load(teams.path(self.path)))
        self.refused("jake", {"op": "show"}, "holds no OC")                              # the tool is not the owner's; theirs is the cockpit

    def test_the_tool_is_listed_and_the_ops_come_from_the_writer(self):
        self.assertEqual(mcp.Room.TOOLS["team"]["properties"]["op"]["enum"], list(seatreg.TEAM_OPS))
        self.assertEqual(mcp.Room.TOOLS["team"]["required"], ["op"])
