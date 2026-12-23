"""P51-4 (plan FF1BD529 D4): a LEAD seats ENGs of its own team only. Fixtures are test_team_seat_op's: oc and cc1 on the room's arc,
orch2 and engi2 on PROJECT_B, teams alpha (room arc) and beta (PROJECT_B), plus here a LEAD on each of alpha and gamma, a LEAD with
no team, and ENGs on alpha and gamma.

The contract under test: the raw request is judged FIRST (before any default is filled), the effective team and arc are the room's
own, `_authorize` judges the proposed or current chair, and start/stop/recover judge it again inside the occupancy transition."""
from room import config, db, mcp, roomconfig, seatreg
from room.occupancy import Occupancy, OccupantRef
from room.seating import Seating
from room.store import Store
from room.tests.test_team_seat_op import TeamBase

ENG = {"vendor": "claude", "roles": ["ENG"]}


class LeadBase(TeamBase):
    def setUp(self):
        super().setUp()
        self.seats.team_record("jake", "create", {"team": "gamma", "label": "Gamma", "assignment": "other work"})
        for name, roles, team in (("lead", ["LEAD"], "alpha"), ("lead2", ["LEAD"], "gamma"), ("lead3", ["LEAD"], None),
                                  ("engi5", ["ENG"], "alpha"), ("engi6", ["ENG"], "gamma")):
            self.seats.apply("jake", "add", {"name": name, "vendor": "claude", "roles": roles, **({"team": team} if team else {})})
        self.seats.apply("oc", "team", {"name": "engi4", "team": "alpha"})
        self.rows.clear()
        self.before = self.on_disk()

    def nothing_changed(self):
        self.assertEqual(self.on_disk(), self.before)

    def lifecycle_occ(self, calls):
        base = type(self.occ)

        class LifecycleOcc(base):
            def spawn(self, name, origin, **kw):
                kw["guard"]()
                calls.append(("start", name))
                return {"generation": 3}

            def stop(self, name, generation, **kw):
                kw["guard"]()
                calls.append(("stop", name, generation))
                return {"stopping": generation}

            def recover(self, name, generation, action, origin, **kw):
                kw["guard"]()
                calls.append(("recover", name, generation, action))
                return {"generation": generation}
        self.seats.occupancy, self.seats.origin = LifecycleOcc(), "http://127.0.0.1:9876"
        return self.seats.occupancy


class LeadIdleBusy(LeadBase):
    def setUp(self):
        super().setUp()
        store, log = Store(), db.Log(self.tmp / "busy.db")
        self.addCleanup(log.close)
        room = mcp.Room(store, log, config.ROOM_ARC)
        seating = Seating(self.tmp / "occupants.json", chairs=("engi4",), arc=config.ROOM_ARC)
        seating.record({"chair": "engi4", "generation": 3, "session_id": "saved"})
        self.live = Occupancy(seating, {}, mcp.Chairs(self.tmp / "busy_tokens.json"), room)
        self.live._set("engi4", "current", OccupantRef("engi4", 3, "saved", {}, {}))
        self.seats.occupancy = self.live

    def test_own_team_busy_mark_is_stored_and_oc_can_clear_it(self):
        echo = self.seats.lifecycle("lead", "busy", {"name": "engi4", "generation": 3, "busy": True})
        mark = self.live.seating.last("engi4")["idle_busy"]
        self.assertEqual(echo["idle_busy"], mark)
        self.assertEqual((mark["generation"], mark["by"], mark["team"], mark["busy"]), (3, "lead", "alpha", True))
        self.seats.lifecycle("oc", "busy", {"name": "engi4", "generation": 3, "busy": False})
        self.assertFalse(self.live.seating.last("engi4")["idle_busy"]["busy"])

    def test_other_team_and_eng_cannot_mark_and_bad_shapes_name_the_refusal(self):
        for actor in ("lead2", "engi4"):
            with self.subTest(actor=actor), self.assertRaises(seatreg.SeatError) as cm:
                self.seats.lifecycle(actor, "busy", {"name": "engi4", "generation": 3, "busy": True})
            self.assertEqual(cm.exception.status, 403)
        for extra in ({"busy": 1}, {"busy": True, "unknown": True}, {"busy": True, "generation": "3"}):
            with self.subTest(extra=extra), self.assertRaises(seatreg.SeatError) as cm:
                self.seats.lifecycle("lead", "busy", {"name": "engi4", "generation": 3, **extra})
            self.assertEqual(cm.exception.status, 400)
        self.assertNotIn("idle_busy", self.live.seating.last("engi4"))

    def test_stale_generation_cannot_write_a_busy_mark(self):
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.lifecycle("lead", "busy", {"name": "engi4", "generation": 2, "busy": True})
        self.assertEqual(cm.exception.status, 409)
        self.assertNotIn("idle_busy", self.live.seating.last("engi4"))


class LeadAdds(LeadBase):
    def test_a_lead_adds_an_eng_that_lands_on_its_own_team_and_arc_with_no_model_set(self):
        echo = self.seats.apply("lead", "add", {"name": "engi7", **ENG})
        self.assertEqual((echo["chair"]["team"], echo["chair"].get("arc"), echo["by"]), ("alpha", None, "lead"))
        self.assertEqual(self.disk("engi7")["models"], {})      # no override: the role/vendor default applies
        self.assertEqual(roomconfig.current().team_holders("alpha"), ("engi4", "engi5", "engi7", "lead"))
        self.assertEqual(self.seats.apply("lead", "add", {"name": "engi8", "vendor": "codex", "roles": ["eng"], "team": "alpha"})["chair"]["team"], "alpha")
        self.assertEqual(self.disk("engi8")["models"], {})       # a Codex ENG keeps its vendor's own default

    def test_models_arc_and_a_foreign_team_are_refused_as_sent_and_no_seat_is_made(self):
        for label, req, word in (("models", {**ENG, "models": {"claude": "claude-opus-5-5"}}, "may not set ['models']"),
                                 ("arc", {**ENG, "arc": "PROJECT_B"}, "may not set ['arc']"),
                                 ("both", {**ENG, "models": {}, "arc": config.ROOM_ARC}, "may not set ['arc', 'models']"),
                                 ("other team", {**ENG, "team": "gamma"}, "own team 'alpha'"),
                                 ("null team", {**ENG, "team": None}, "own team 'alpha'")):
            with self.subTest(label=label):
                self.refused("lead", "add", {"name": "engi9", **req}, 403, word)
        self.nothing_changed()

    def test_any_role_other_than_exactly_eng_is_refused_by_name(self):
        for roles in (["DESK"], ["LEAD"], ["OC"], ["STEW"], ["QCA"], ["ENG", "VAL"], ["ENG", "DESK"], [], "ENG", ["ENG", "ENG"]):
            with self.subTest(roles=roles):
                self.refused("lead", "add", {"name": "engi9", "vendor": "claude", "roles": roles}, 403, "may add only an ENG")
        self.nothing_changed()

    def test_every_other_op_is_refused_by_name_on_its_own_teams_eng_too(self):
        reqs = {"remove": {"name": "engi4"}, "roles": {"name": "engi4", "roles": ["ENG", "VAL"]},
                "models": {"name": "engi4", "models": {}}, "vendor": {"name": "engi4", "vendor": "codex"},
                "permission": {"name": "engi4", "permission": "browser", "enabled": True},
                "rename": {"name": "engi4", "to": "engi44"}, "team": {"name": "engi4", "team": None},
                "remote_control": {"name": "engi4", "remote_control": True}, "mods": {"name": "engi4", "mods": True},
                "mail": {"name": "engi4", "mail": "hook"}, "stream": {"name": "engi4", "stream": True},
                "restore": {"name": "engi4"}}
        for op, req in reqs.items():
            with self.subTest(op=op):
                self.refused("lead", op, req, 403, f"not {op!r}")
        self.nothing_changed()

    def test_a_lead_with_no_team_can_seat_nothing(self):
        self.refused("lead3", "add", {"name": "engi9", **ENG}, 403, "has no team")
        self.nothing_changed()

    def test_the_oc_path_is_unchanged_and_still_takes_models_and_other_teams(self):
        self.seats.apply("oc", "add", {"name": "engi9", **ENG, "models": {"claude": "claude-sonnet-5-5"}, "team": "gamma"})
        self.assertEqual(self.disk("engi9")["team"], "gamma")


class LeadLifecycle(LeadBase):
    def test_a_lead_starts_stops_and_recovers_its_own_teams_eng(self):
        calls = []
        self.lifecycle_occ(calls)
        self.assertEqual(self.seats.lifecycle("lead", "start", {"name": "engi4"})["generation"], 3)
        self.assertEqual(self.seats.lifecycle("lead", "stop", {"name": "engi4", "generation": 3})["stopping"], 3)
        self.seats.lifecycle("lead", "recover", {"name": "engi5", "generation": 3, "action": "fresh"})
        self.assertEqual(calls, [("start", "engi4"), ("stop", "engi4", 3), ("recover", "engi5", 3, "fresh")])

    def test_everything_else_is_refused_by_name_and_nothing_reaches_the_occupancy(self):
        calls = []
        self.lifecycle_occ(calls)
        for name, word in (("engi6", "not on team 'alpha'"), ("engi2", "not on team 'alpha'"), ("cc1", "ENG seats only"),
                           ("lead2", "ENG seats only"), ("oc", "ENG seats only"), ("lead", "own seat"), ("missing", "not a seat")):
            for op, extra in (("start", {}), ("stop", {"generation": 1}), ("recover", {"generation": 1, "action": "fresh"})):
                with self.subTest(name=name, op=op), self.assertRaises(seatreg.SeatError) as cm:
                    self.seats.lifecycle("lead", op, {"name": name, **extra})
                self.assertEqual(cm.exception.status, 403 if name != "missing" else 404, cm.exception.detail)
                self.assertIn(word, cm.exception.detail)
        self.assertEqual(calls, [])

    def test_force_and_cancel_handoff_are_refused_by_name(self):
        self.lifecycle_occ([])
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.lifecycle("lead", "stop", {"name": "engi4", "generation": 3, "force": True})
        self.assertEqual((cm.exception.status, "may not force a stop" in cm.exception.detail), (403, True))
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.lifecycle("lead", "cancel_handoff", {"name": "engi4"})
        self.assertEqual((cm.exception.status, "not 'cancel_handoff'" in cm.exception.detail), (403, True))

    def test_a_lead_with_no_team_starts_nothing(self):
        calls = []
        self.lifecycle_occ(calls)
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.lifecycle("lead3", "start", {"name": "engi4"})
        self.assertIn("has no team", cm.exception.detail)
        self.assertEqual(calls, [])

    def test_the_authority_is_judged_again_inside_the_transition(self):
        """The seat leaves the team between the call and the occupancy's guarded transition: the guard reads the CURRENT registry."""
        seats, outcome = self.seats, []

        class Racing(type(self.occ)):
            def stop(self, name, generation, **kw):
                seats.apply("oc", "team", {"name": name, "team": None})          # moved away after the entry check passed
                kw["guard"]()
                outcome.append("stopped")                                           # never reached
        self.seats.occupancy = Racing()
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.lifecycle("lead", "stop", {"name": "engi4", "generation": 3})
        self.assertIn("not on team 'alpha'", cm.exception.detail)
        self.assertEqual(outcome, [])


class LeadScopeUnits(LeadBase):
    def test_a_target_on_another_arc_is_refused_even_if_the_registry_could_never_hold_it(self):
        cfg = roomconfig.current()
        stray = roomconfig.Chair("claude", roles=("ENG",), team="alpha", arc="PROJECT_B")
        with self.assertRaises(seatreg.SeatError) as cm:
            seatreg._authorize("lead", "stray", (), cfg, "start", target_arc="PROJECT_B", target=stray)
        self.assertIn("manages seats on", cm.exception.detail)

    def test_a_missing_target_is_refused_not_assumed_ok(self):
        with self.assertRaises(seatreg.SeatError) as cm:
            seatreg._authorize("lead", "x", (), roomconfig.current(), "add", target_arc=None, target=None)
        self.assertIn("ENG seats only", cm.exception.detail)

    def test_only_a_team_manager_takes_the_branch(self):
        cfg = roomconfig.current()
        self.assertEqual([c for c in cfg.chairs if seatreg._team_manager(cfg, c)], ["lead", "lead2", "lead3"])
