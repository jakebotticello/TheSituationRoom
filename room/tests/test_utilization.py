"""Chair utilization (owner room:130687; oc ruling note room:130846; cxs2 room:130831 and room:130978): a recommendation to
OC when a surplus chair has sat idle, or one ENG sits busy under a real queue. Never an action.

    python -m unittest room.tests.test_utilization
"""
import pathlib
import tempfile
import unittest
from unittest import mock

from room import board, config, db, roles, utilization
from room.store import Store

ARC = "T_arc"
T0 = 1_000_000.0


class Util(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.clock = T0
        self.roles = {"oc": ("OC",), "dsk": ("DESK",), "cc1": ("ENG",), "cc2": ("ENG",), "cc3": ("ENG",)}
        self.state = {"oc": "busy", "dsk": "idle", "cc1": "idle", "cc2": "idle", "cc3": "gone"}
        self.stamp = {}
        self.blockers = {}
        self.claims = {}
        self.reach = {"oc": True}

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def util(self):
        return utilization.Utilization(
            self.store, self.log, ARC, chairs_of=lambda: list(self.roles), roles_of=lambda c: self.roles[c],
            state_of=lambda c: self.state.get(c), stamp_of=lambda c: self.stamp.get(c),
            blockers_of=lambda c: self.blockers.get(c, []), claims_of=lambda: self.claims, oc_of=lambda: ["oc"],
            reachable=lambda c: self.reach.get(c, False), now=lambda: self.clock)

    def tick(self, u, seconds=300):
        self.clock += seconds
        return u.pass_()

    def reports(self):
        return [e for e in sorted(self.store.events.values(), key=lambda e: e["seq"])
                if (e.get("meta") or {}).get(utilization.MARK)]

    # ---- close -----------------------------------------------------------------------------------------------------
    def test_a_surplus_chair_idle_ten_minutes_over_two_looks_is_recommended_once(self):
        u = self.util()
        self.state["cc2"] = "busy"                                      # cc1 idle under a busy peer: the surplus one
        self.assertEqual([u.pass_(), self.tick(u), self.tick(u), self.tick(u)], [0, 0, 1, 0])   # 600 s, third look
        [r] = self.reports()
        self.assertEqual((r["from"], r["to"], r["kind"], r["meta"]["event"]), ("room", ["oc"], "report", "close"))
        self.assertEqual(r["meta"]["chairs"], ["cc1"])                  # cc2 stays: the last holder is never named
        self.assertIn("keep at least 1", r["body"])
        self.assertEqual([self.tick(u) for _ in range(4)], [0, 0, 0, 0])   # once per idle stretch

    def test_one_free_look_is_not_ten_minutes(self):
        u = self.util()
        self.assertEqual([u.pass_(), self.tick(u)], [0, 0])
        self.assertEqual(self.reports(), [])

    def test_a_turn_between_the_looks_resets_the_stretch(self):
        u = self.util()
        u.pass_()
        for _ in range(3):
            self.stamp["cc1"] = self.clock + 250                        # a turn each interval: the stamp keeps moving
            self.stamp["cc2"] = self.clock + 250
            self.assertEqual(self.tick(u), 0)
        self.assertEqual(self.reports(), [])

    def test_a_blocker_keeps_a_chair_out(self):
        for why in ("worktree", "board row", "approval", "mail", "handoff"):
            self.blockers = {"cc1": [why], "cc2": [why]}
            u = self.util()
            self.assertEqual(sum([u.pass_()] + [self.tick(u) for _ in range(4)]), 0, why)
        self.assertEqual(self.reports(), [])

    def test_the_sole_holder_and_oc_and_desk_are_never_named(self):
        self.state["cc2"] = "gone"                                      # one live ENG: a group of one
        u = self.util()
        self.assertEqual(sum([u.pass_()] + [self.tick(u) for _ in range(4)]), 0)
        self.state["oc"] = "idle"                                       # OC and DESK idle, no peer: still never
        self.assertEqual(sum(self.tick(u) for _ in range(4)), 0)

    def test_both_idle_names_all_but_one(self):
        self.state["cc3"] = "idle"
        u = self.util()
        u.pass_()
        for _ in range(4):
            self.tick(u)
        [r] = self.reports()
        self.assertEqual(len(r["meta"]["chairs"]), 2)                   # three ENG live: two named, one stays
        self.assertIn("keep at least 1", r["body"])

    def test_no_reachable_oc_records_nothing_and_speaks_when_it_returns(self):
        self.reach["oc"] = False
        u = self.util()
        u.pass_()
        for _ in range(4):
            self.tick(u)
        self.assertEqual(self.reports(), [])
        self.reach["oc"] = True
        self.assertEqual(self.tick(u), 1)

    def test_not_ready_judges_nothing(self):
        u = self.util()
        u.ready = lambda: False
        self.assertEqual([self.tick(u) for _ in range(5)], [0] * 5)

    # ---- launch ----------------------------------------------------------------------------------------------------
    def busy_with(self, rows, chair="cc1"):
        self.state[chair] = "busy"
        self.claims = {chair: rows}

    def test_two_claimed_rows_and_ten_busy_minutes_with_no_free_peer_is_one_strong_report(self):
        self.state["cc2"] = "busy"
        self.busy_with(["cc11#1", "cc11#2"])
        u = self.util()
        self.assertEqual([u.pass_(), self.tick(u), self.tick(u)], [0, 0, 1])   # busy 600 s at the third look
        [r] = self.reports()
        self.assertEqual((r["meta"]["event"], r["meta"]["chair"], r["meta"]["queue"]),
                         ("launch", "cc1", ["cc11#1", "cc11#2"]))
        self.assertIn("STRONG", r["body"])
        self.assertIn("cc11#1, cc11#2", r["body"])
        self.assertEqual([self.tick(u) for _ in range(3)], [0, 0, 0])   # suppressed for the load stretch

    def test_a_free_same_arc_eng_turns_it_into_a_reassign(self):
        self.busy_with(["a", "b"])                                      # cc2 idle and free
        u = self.util()
        u.pass_()
        for _ in range(3):
            self.tick(u)
        launch = [r for r in self.reports() if r["meta"]["event"] == "launch"]
        self.assertEqual(len(launch), 1)
        self.assertEqual(len(self.reports()), 1)                        # and no "close cc2" beside "reassign to cc2"
        self.assertEqual(launch[0]["meta"]["peer"], "cc2")
        self.assertIn("reassigning to cc2", launch[0]["body"])
        self.assertNotIn("STRONG", launch[0]["body"])

    def test_a_claimed_but_idle_chair_is_not_load(self):
        self.state["cc2"] = "busy"
        self.claims = {"cc1": ["a", "b"]}                               # cc1 idle: it may be waiting on VAL
        self.blockers = {"cc1": ["board row"]}                          # (the daemon reports its claimed rows as one)
        u = self.util()
        self.assertEqual(sum([u.pass_()] + [self.tick(u) for _ in range(5)]), 0)

    def test_moved_builder_flag_and_commit_exclusion_control_launch_and_peers(self):
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f not in ("builds", "excluded_from_surplus")))
                 for key, row in roles.ROLE_TABLE.items()}
        table["REV"]["behaviors"] += ("builds",)
        self.roles.update(cc1=("revw",), cc2=("REV", "Desk"))
        self.busy_with(["a", "b"])
        with mock.patch.object(roles, "ROLE_TABLE", table):
            u = self.util()
            u.pass_()
            self.tick(u)
            self.tick(u)
        [r] = [e for e in self.reports() if e["meta"]["event"] == "launch"]
        self.assertIsNone(r["meta"]["peer"])
        self.assertEqual((r["arc"], r["to"]), (ARC, ["oc"]))

    def test_one_row_or_no_row_is_silent(self):
        self.state["cc2"] = "busy"
        self.busy_with(["a"])
        u = self.util()
        self.assertEqual(sum([u.pass_()] + [self.tick(u) for _ in range(5)]), 0)
        self.claims = {}
        self.assertEqual(sum(self.tick(u) for _ in range(3)), 0)

    def test_an_idle_look_ends_the_stretch_and_a_new_one_reports_again(self):
        self.state["cc2"] = "busy"
        self.busy_with(["a", "b"])
        u = self.util()
        u.pass_()
        for _ in range(3):
            self.tick(u)
        self.assertEqual(len(self.reports()), 1)
        self.state["cc1"] = "idle"
        self.tick(u)
        self.busy_with(["a", "b"])
        u.pass_()
        n = sum(self.tick(u) for _ in range(4))
        self.assertEqual((n, len(self.reports())), (1, 2))

    def test_orders_and_bound_worktrees_alone_say_nothing(self):
        self.state["cc2"] = "busy"
        self.state["cc1"] = "busy"
        self.blockers = {"cc1": ["worktree", "mail"]}                   # load-looking, but no claimed rows
        u = self.util()
        self.assertEqual(sum([u.pass_()] + [self.tick(u) for _ in range(5)]), 0)

    # ---- the row derivation ---------------------------------------------------------------------------------------
    def test_owned_rows_counts_open_owned_and_claimed_rows_and_never_a_deferred_one(self):
        board.record(self.log, self.store, "cc1", ARC, "add", "k1", {"lede": "one"}, owner="cc1")
        board.record(self.log, self.store, "cc1", ARC, "add", "k2", {"lede": "two"}, owner="cc1")
        board.record(self.log, self.store, "cc1", ARC, "defer", "k2", {"lede": "two"}, strict=False, owner="cc1")
        board.record(self.log, self.store, "oc", ARC, "add", "k3", {"lede": "three"}, owner="oc")
        board.record(self.log, self.store, "cc2", ARC, "claim", "k3", {"lede": "three"}, strict=False, owner="oc")
        self.assertEqual(utilization.owned_rows(self.store, ARC), {"cc1": ["k1"], "cc2": ["k3"]})   # a claim moves it

    def test_a_role_edit_between_passes_regroups_the_chairs(self):
        self.state["cc2"] = "gone"                                      # cc1 alone in ENG: nothing to close
        u = self.util()
        self.assertEqual(sum([u.pass_()] + [self.tick(u) for _ in range(4)]), 0)
        self.state["cc2"] = "idle"
        self.roles["cc2"] = ("QC",)                                     # seat roles are live: cc2 is not an ENG now
        self.assertEqual(sum(self.tick(u) for _ in range(4)), 0)
        self.roles["cc2"] = ("ENG",)                                    # and back: both are ENG again, cc1 is surplus
        n = [self.tick(u) for _ in range(4)]
        self.assertEqual(sum(n), 1)

    def test_the_daemon_reads_roles_and_chairs_live_from_the_current_config(self):
        # cxqc F1 (room:132094): a bound roles_of captured the boot's RoomConfig, so a role edit regrouped nothing
        src = (pathlib.Path(config.__file__).parent / "runtime.py").read_text(encoding="utf-8")
        self.assertIn("roles_of=lambda c: roomconfig.current().roles_of(c)", src)
        self.assertNotIn("roles_of=roomconfig.current().roles_of", src)

    def test_the_interval_key_exists_and_is_five_minutes(self):
        self.assertEqual(config.INTERVALS["utilization"], 300.0)


if __name__ == "__main__":
    unittest.main()
