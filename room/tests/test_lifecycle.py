"""The lifecycle watch (oc _883, cxc2 _39): notices fire once per (session, threshold), in the right kind, to the right
seat, and survive a restart. A real log and store in a temp root; no relay, no live state, no process touched.
"""
import dataclasses
import datetime
import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import bridge, config, db, lifecycle, roles, roomconfig
from room.store import Store

CFG = roomconfig.parse('''
[chairs.oc]
vendor = "claude"
roles = ["OC"]
walk = false

[chairs.cc5]
vendor = "claude"
roles = ["ENG"]
''')
NOW = datetime.datetime(2026, 9, 24, 16, 0, tzinfo=datetime.timezone.utc)


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.log = db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.room = types.SimpleNamespace(log=self.log, store=Store(), arc=config.ROOM_ARC, relay_root=None)
        self.comps = {}
        self.watch = self.new_watch()

    def new_watch(self, cfg=CFG):
        return lifecycle.Watch(self.room, path=self.dir / "lifecycle.json",
                               compactions=lambda p: self.comps.get(pathlib.Path(p).stem, 0), clock=NOW.timestamp, cfg=cfg)

    def row(self, chair, role, sid, pct, room_chair=True, window=None, presence=None):
        """`pct` of the window, as context.py shapes it: used = pct of a 1M window (engineers back on 1M, oc g85 72825)."""
        window = window or 1_000_000
        return {"chair": chair, "role": role, "session_id": sid, "vendor": "claude", "arc": config.ROOM_ARC,
                "cwd": str(self.dir), "origin": "room" if room_chair else None, "presence": presence or ("room" if room_chair else "relay"),
                "context": {"used": round(pct * window / 100), "window": window, "pct": pct,
                            "read_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ")}}

    def bodies(self, to):
        with self.room.store.lock:
            evs = sorted(self.room.store.events.values(), key=lambda e: e["seq"])
        return [e["body"] for e in evs if e["to"] == [to] and (e.get("meta") or {}).get("event") == "lifecycle"]

    def said(self):
        with self.room.store.lock:
            evs = sorted(self.room.store.events.values(), key=lambda e: e["seq"])
        return [(e["to"][0], e["kind"], e["meta"]["threshold"]) for e in evs if (e.get("meta") or {}).get("event") == "lifecycle"]


class Watch(Rig):
    def test_an_identified_idle_suspension_does_not_fire_on_its_saved_context(self):
        row = dict(self.row("cc5", "ENG", "s-cc5", 91, presence="vacant"),
                   idle_suspended={"how": "idle timeout", "resume": True})
        self.watch.pass_([row])
        self.assertEqual(self.said(), [])
        del row["idle_suspended"]
        self.watch.pass_([row])
        self.assertIn(("cc5", "order", "cc_tcp"), self.said())

    def test_a_cc_seat_at_the_seam_is_told_once_with_oc_and_never_again_even_after_a_restart(self):
        rows = [self.row("cc5", "ENG", "s-cc5", 40)]                 # 400k used
        self.watch.pass_(rows)
        self.watch.pass_(rows)
        self.new_watch().pass_(rows)                                  # a restart reads the same record
        self.assertEqual(self.said(), [("cc5", "say", "cc_seam"), ("oc", "say", "cc_seam")])

    def test_a_cc_seat_at_ten_percent_gets_an_urgent_order_and_oc_is_told(self):
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 91)])       # 9% headroom, straight past the seam
        self.assertEqual(self.said(), [("cc5", "order", "cc_tcp"), ("oc", "say", "cc_tcp")])

    def test_one_compaction_tells_oc_counted_one_per_boundary(self):
        """Owner room:72791: no more compactions, so the first is the limit. Its summary line is not a second one."""
        self.assertEqual(config.CC_MAX_COMPACTIONS, 1)
        t = self.dir / "s-cc5.jsonl"
        line = '{"type":"system","subtype":"compact_boundary"}\n{"type":"user","isCompactSummary":true}\n'
        t.write_text(line, encoding="utf-8")
        self.watch = lifecycle.Watch(self.room, path=self.dir / "lifecycle.json", clock=NOW.timestamp, cfg=CFG)
        with mock.patch.object(lifecycle, "transcript_path", lambda cwd, sid: str(self.dir / f"{sid}.jsonl")):
            self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20)])
        self.assertEqual(self.said(), [("cc5", "order", "cc_compactions"), ("oc", "say", "cc_compactions")])
        self.assertIn("you have compacted 1 time(s), the limit", self.bodies("cc5")[0])

    def test_an_oc_room_chair_past_its_handoff_is_ordered_and_nothing_goes_on_the_desk(self):
        self.watch.pass_([self.row("oc", "OC", "s-oc", 41)])          # 410k: past OC's 400k handoff
        self.assertEqual(self.said(), [("oc", "order", "oc_hard")], "a room chair acts on its order: nothing on the Desk")

    def test_an_oc_past_its_hard_stop_is_pressed_to_hand_off_once_per_interval_until_a_swap_is_moving(self):
        """Owner room:214319: the room never closes the current OC at its hard stop, so it presses the handoff instead."""
        rows = [self.row("oc", "OC", "s-oc", 51)]                      # 510k: past OC's 500k hard stop
        self.watch.pass_(rows)
        self.watch.pass_(rows)                                         # the same interval: nothing new
        self.assertEqual(self.said(), [("oc", "order", "oc_hard"), ("oc", "order", "oc_press")])
        later = lifecycle.Watch(self.room, path=self.dir / "lifecycle.json", cfg=CFG, compactions=lambda p: 0,
                                clock=lambda: NOW.timestamp() + config.OC_PRESS_S)
        later.pass_(rows)                                              # the next interval, still no successor: again
        self.assertEqual(self.said()[-1], ("oc", "order", "oc_press"))
        self.assertEqual(len(self.said()), 3)
        self.room.occupancy = types.SimpleNamespace(ref=lambda chair, role="current": object() if role == "candidate" else None)
        after = lifecycle.Watch(self.room, path=self.dir / "lifecycle.json", cfg=CFG, compactions=lambda p: 0,
                                clock=lambda: NOW.timestamp() + 2 * config.OC_PRESS_S)
        after.pass_(rows)                                              # a candidate is booting: the swap is moving
        self.assertEqual(len(self.said()), 3)

    def later(self, seconds, clock=None):
        """The same record, a fresh watch `seconds` on."""
        return lifecycle.Watch(self.room, path=self.dir / "lifecycle.json", cfg=CFG, clock=clock or (lambda: NOW.timestamp() + seconds),
                               compactions=lambda p: self.comps.get(pathlib.Path(p).stem, 0))

    def test_an_oc_past_its_handoff_point_is_pressed_by_that_name_from_the_next_interval(self):
        """orch#130: the press was keyed to the hard stop alone, so an OC that deferred its handoff order heard it once. Same pass:
        only the once-only order. A reminder, not a guarantee the order is obeyed."""
        rows = [self.row("oc", "OC", "s-oc", 41)]                     # 410k: past the 400k handoff point, under the 500k hard stop
        self.watch.pass_(rows)
        self.assertEqual(self.said(), [("oc", "order", "oc_hard")])
        self.later(config.OC_PRESS_S).pass_(rows)
        self.assertEqual(self.said()[-1], ("oc", "order", "oc_press"))
        self.assertIn("past its handoff limit", self.bodies("oc")[-1])
        self.assertNotIn("hard stop", self.bodies("oc")[-1], "never named for the hard stop it has not reached")
        self.later(config.OC_PRESS_S + 5).pass_(rows)
        self.assertEqual(len(self.said()), 2, "once per interval: the order, then one press")

    def test_the_pass_right_after_the_order_sends_nothing(self):
        """QCA 624978 F1: the order's own bucket is marked, so the first press is the next bucket and not the next pass."""
        rows = [self.row("oc", "OC", "s-oc", 41)]
        self.watch.pass_(rows)
        self.watch.pass_(rows)                                         # same clock: still the order's bucket
        self.assertEqual(self.said(), [("oc", "order", "oc_hard")])

    def test_an_oc_that_compacted_is_pressed_by_that_name_from_the_next_interval(self):
        self.comps["s-oc"] = 1
        rows = [self.row("oc", "OC", "s-oc", 10)]
        self.watch.pass_(rows)
        self.assertEqual(self.said(), [("oc", "order", "oc_compaction")])
        self.later(config.OC_PRESS_S).pass_(rows)
        self.assertEqual(self.said()[-1], ("oc", "order", "oc_press"))
        self.assertIn("has compacted 1 time(s)", self.bodies("oc")[-1])
        self.assertNotIn("hard stop", self.bodies("oc")[-1])
        self.room.occupancy = types.SimpleNamespace(ref=lambda chair, role="current": object() if role == "candidate" else None)
        self.later(2 * config.OC_PRESS_S).pass_(rows)
        self.assertEqual(len(self.said()), 2, "a successor is booting: the swap is moving, no more reminders")

    def test_an_oc_under_its_handoff_point_is_not_pressed(self):
        self.watch.pass_([self.row("oc", "OC", "s-oc", 20)])
        self.later(config.OC_PRESS_S).pass_([self.row("oc", "OC", "s-oc", 20)])
        self.assertEqual(self.said(), [])

    def unreadable(self, chair, role, sid, state="busy", error="no assistant turn with usage in the last 512 KB of x"):
        return dict(self.row(chair, role, sid, 10), state=state, context={"error": error})

    def test_an_unreadable_seat_is_told_after_the_grace_every_interval_and_the_owner_once(self):
        """orch#130: a seat with no reading at all was skipped, so no seam, handoff or compaction notice could ever fire."""
        now = [NOW.timestamp()]
        watch = lifecycle.Watch(self.room, path=self.dir / "lifecycle.json", cfg=CFG, clock=lambda: now[0],
                                compactions=lambda p: 0)
        rows = [self.unreadable("cc5", "ENG", "s-cc5")]
        watch.pass_(rows)
        self.assertEqual(self.said(), [], "first sight: inside the grace")
        now[0] += config.CAP_GRACE_S
        watch.pass_(rows)
        self.assertEqual(self.said(), [("cc5", "say", "unreadable"), ("oc", "say", "unreadable"), ("jake", "say", "unreadable_jake")])
        self.assertIn("cannot be read (no assistant turn", self.bodies("cc5")[0])
        now[0] += 10
        watch.pass_(rows)
        self.assertEqual(len(self.said()), 3, "the same interval: nothing new")
        now[0] += config.OC_PRESS_S
        watch.pass_(rows)
        self.assertEqual(self.said()[3:], [("cc5", "say", "unreadable"), ("oc", "say", "unreadable")], "re-pressed; the owner is not")

    def test_an_unreadable_oc_is_told_once_not_twice_and_a_reading_ends_the_episode(self):
        now = [NOW.timestamp()]
        watch = lifecycle.Watch(self.room, path=self.dir / "lifecycle.json", cfg=CFG, clock=lambda: now[0],
                                compactions=lambda p: 0)
        watch.pass_([self.unreadable("oc", "OC", "s-oc")])
        now[0] += config.CAP_GRACE_S
        watch.pass_([self.unreadable("oc", "OC", "s-oc")])
        self.assertEqual(self.said(), [("oc", "say", "unreadable"), ("jake", "say", "unreadable_jake")])
        now[0] += 5
        watch.pass_([self.row("oc", "OC", "s-oc", 10)])                # it reads again
        now[0] += 5
        watch.pass_([self.unreadable("oc", "OC", "s-oc")])
        self.assertEqual(len(self.said()), 2, "a new episode starts with a new grace")
        now[0] += config.CAP_GRACE_S
        watch.pass_([self.unreadable("oc", "OC", "s-oc")])
        self.assertEqual(self.said()[2:], [("jake", "say", "unreadable_jake")],
                         "dark, readable, dark past the grace: the owner hears the second episode; the OC's interval holds")
        now[0] += 10
        watch.pass_([self.unreadable("oc", "OC", "s-oc")])
        self.assertEqual(len(self.said()), 3, "one say per episode, not per pass")

    def test_every_occupied_state_is_watched_and_a_booting_or_empty_one_is_not(self):
        for state, told in (("idle", True), ("busy", True), ("waiting-approval", True), ("waiting-input", True),
                            ("starting", False), ("vacant", False), ("detached", False), ("gone", False)):
            with self.subTest(state=state):
                self.setUp()
                now = [NOW.timestamp()]
                watch = lifecycle.Watch(self.room, path=self.dir / "lifecycle.json", cfg=CFG, clock=lambda: now[0],
                                        compactions=lambda p: 0)
                rows = [self.unreadable("cc5", "ENG", "s-cc5", state=state)]
                watch.pass_(rows)
                now[0] += config.CAP_GRACE_S
                watch.pass_(rows)
                self.assertEqual(bool(self.said()), told)

    def test_only_a_seated_chair_with_no_reading_at_all_is_told_unreadable(self):
        now = [NOW.timestamp()]
        watch = lifecycle.Watch(self.room, path=self.dir / "lifecycle.json", cfg=CFG, clock=lambda: now[0],
                                compactions=lambda p: 0)
        old = self.row("cc5", "ENG", "s-cc5", 10)
        old["context"]["read_at"] = (NOW - datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = [old, self.unreadable("cc6", "ENG", "s-vacant", state="vacant"),
                dict(self.unreadable("cc7", "ENG", "s-relay"), origin=None, presence="relay")]
        watch.pass_(rows)
        now[0] += config.CAP_GRACE_S
        watch.pass_(rows)
        self.assertEqual(self.said(), [], "an idle seat's old reading, a vacant seat and a relay seat are all quiet")

    def test_the_owners_hold_mutes_oc_seam_and_hard_until_it_ends(self):
        held = [True]
        self.watch.hold_for = lambda chair: {"by": "jake"} if chair == "oc" and held[0] else None
        row = self.row("oc", "OC", "s-oc", 60)
        self.watch.pass_([row])
        self.assertEqual(self.said(), [])
        held[0] = False
        self.watch.pass_([row])                                        # 600k is past the 500k hard stop too: pressed as well
        self.assertEqual(self.said(), [("oc", "order", "oc_hard"), ("oc", "order", "oc_press")])

    def test_a_room_oc_compaction_is_its_order_and_not_a_desk_item(self):
        """oc room:5622: the Desk carries only what needs the owner. A relay OC seat still gets its line (the test above)."""
        self.comps["s-oc"] = 1
        self.watch.pass_([self.row("oc", "OC", "s-oc", 10)])
        self.assertEqual(self.said(), [("oc", "order", "oc_compaction")])

    def test_a_turn_never_fires_there_are_no_turn_points(self):
        """Owner room:131468 (oc#182): no turn points for any role, OC and VAL included."""
        self.watch.pass_([dict(self.row("oc", "OC", "s-oc", 10), turn=99), dict(self.row("val", "VAL", "s-val", 10), turn=99)])
        self.assertEqual(self.said(), [])


class Tokens(Rig):
    """oc g83 room:70837: absolute used-token points per chair, whatever the window, re-armed per compaction. The
    defaults are the owner's room:131468 (oc#182): OC 300k/400k, every other role 350k/450k; the live numbers are the owner's."""

    def test_the_defaults_are_pinned(self):
        self.assertEqual({r: tuple(roomconfig.default_limits()[r].values()) for r in roomconfig.ROLES},
                         {"OC": (300_000, 400_000, 500_000), "STEW": (300_000, 400_000, 500_000), "LEAD": (300_000, 400_000, 500_000),
                                                     **{r: (350_000, 450_000, 550_000)
                                                        for r in ("ENG", "DESK", "QCA", "REV", "VAL")}})
        self.assertEqual(set(roomconfig.default_limits()), set(roomconfig.ROLES))
        self.assertEqual(roomconfig.role_table.with_behavior("warm_handoff"), ("OC", "VAL", "STEW"))

    def test_a_desk_chair_takes_the_cc_path(self):
        """Owner room:131468: DESK is the same as the CC seats."""
        self.watch.pass_([self.row("dsk", "DESK", "s-dsk", 36)])
        self.assertEqual(self.said(), [("dsk", "say", "cc_seam"), ("oc", "say", "cc_seam")])

    def test_the_live_role_limits_move_the_notices(self):
        """oc#182: The owner's numbers from Settings > Roles, not config's, decide when a chair is told."""
        live = dict(roomconfig.default_limits(), ENG={"seam": 100_000, "handoff": 200_000, "hard": 300_000})
        self.watch = self.new_watch(dataclasses.replace(CFG, role_limits=live))
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 15)])
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 21)])
        self.assertEqual(self.said(), [("cc5", "say", "cc_seam"), ("oc", "say", "cc_seam"),
                                       ("cc5", "order", "cc_tcp"), ("oc", "say", "cc_tcp")])
        self.assertIn("past the 200k hand-off point", self.bodies("cc5")[1])

    def test_a_multi_role_chair_takes_the_lowest_of_its_roles(self):
        """All held roles supply limits and behaviors; the primary remains display identity."""
        cfg = roomconfig.parse('[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\n\n'
                               '[chairs.cc5]\nvendor = "claude"\nroles = ["ENG", "VAL"]\n')
        live = dict(roomconfig.default_limits(), VAL={"seam": 200_000, "handoff": 400_000, "hard": 600_000})
        self.watch = self.new_watch(dataclasses.replace(cfg, role_limits=live))
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 21)])
        self.assertEqual(self.said(), [("cc5", "say", "oc_seam")])
        self.assertIn("warm handoff", self.bodies("cc5")[0])

    def test_each_role_order_has_warm_thresholds_and_only_oc_has_ledger_and_hold(self):
        for extra in ("OC", "VAL"):
            for held in (("ENG", extra), (extra, "ENG")):
                with self.subTest(held=held):
                    seat = "seat_" + extra.lower() + str(held[0] == "ENG")
                    cfg = roomconfig.RoomConfig(chairs={seat: roomconfig.Chair("claude", roles=held)})
                    watch = self.new_watch(cfg)
                    shots = []
                    watch.snapshot = lambda *a: shots.append(a)
                    sid = "s-" + seat
                    with mock.patch.object(watch, "compactions", return_value=1):
                        watch.pass_([self.row(seat, held[0], sid, 10)])
                    self.assertEqual(bool(shots), extra == "OC")
                    watch.hold_for = lambda chair: {"by": "jake"}
                    watch.pass_([self.row(seat, held[0], sid, 60)])
                    hard = [e for e in self.room.store.events.values()
                            if e.get("meta", {}).get("session_id") == sid
                            and e.get("meta", {}).get("threshold") == "oc_hard"]
                    self.assertEqual(len(hard), int(extra == "VAL"))

    def test_relay_row_does_not_borrow_configured_roles_from_same_chair_name(self):
        cfg = roomconfig.RoomConfig(chairs={"cc5": roomconfig.Chair("claude", roles=("ENG", "OC"))})
        watch = self.new_watch(cfg)
        watch.pass_([self.row("cc5", "engi", "relay-only", 36, room_chair=False)])
        self.assertTrue(any(t.startswith("cc_seam") for c, k, t in self.said() if c == "cc5"))
        self.assertFalse(any(t == "oc_seam" for c, k, t in self.said()))

    def test_warm_ledger_and_hold_flags_can_have_distinct_owners(self):
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"]
                 if f not in ("warm_handoff", "ledger_handoff", "held_when_away"))) for key, row in roles.ROLE_TABLE.items()}
        table["ENG"]["behaviors"] += ("warm_handoff",)
        table["REV"]["behaviors"] += ("ledger_handoff",)
        table["QCA"]["behaviors"] += ("held_when_away",)
        with mock.patch.object(roles, "ROLE_TABLE", table):
            for i, held in enumerate((("ENG", "REV"), ("ENG", "QCA"), ("ENG",))):
                seat, sid = "moved" + str(i), "sid-moved" + str(i)
                watch = self.new_watch(roomconfig.RoomConfig(chairs={seat: roomconfig.Chair("claude", roles=held)}))
                shots = []
                watch.snapshot = lambda *a: shots.append(a)
                watch.hold_for = lambda chair: {"by": "jake"}
                with mock.patch.object(watch, "compactions", return_value=1):
                    watch.pass_([self.row(seat, held[0], sid, 10)])
                self.assertEqual(bool(shots), "REV" in held)
                watch.pass_([self.row(seat, held[0], sid, 60)])
                hard = [e for e in self.room.store.events.values() if e.get("meta", {}).get("session_id") == sid
                        and e.get("meta", {}).get("threshold") == "oc_hard"]
                self.assertEqual(bool(hard), "QCA" not in held)

    def test_codex_eng_gets_seam_and_limit_in_its_inbox_without_compaction_count(self):
        row = dict(self.row("cxe2", "ENG", "s-cxe2", 36), vendor="codex")
        self.watch.pass_([row])
        row["context"]["used"], row["context"]["pct"] = 460_000, 46
        self.watch.pass_([row])
        self.assertEqual(self.said(), [("cxe2", "say", "cc_seam@?"), ("oc", "say", "cc_seam@?"),
                                       ("cxe2", "order", "cc_tcp@?"), ("oc", "say", "cc_tcp@?")])
        inbox = bridge.unread(self.room.store, "cxe2", bridge.NO_CUTOFF)
        self.assertEqual([(e["kind"], e["meta"]["threshold"]) for e in inbox],
                         [("order", "cc_tcp@?"), ("say", "cc_seam@?")])
        self.assertTrue(all("compaction count is unknown" in e["body"] for e in inbox))

    def test_codex_rev_uses_the_cc_token_points(self):
        row = dict(self.row("cxc2", "REV", "s-cxc2", 36), vendor="codex")
        self.watch.pass_([row])
        row["context"]["used"], row["context"]["pct"] = 460_000, 46
        self.watch.pass_([row])
        self.assertEqual(self.said(), [("cxc2", "say", "cc_seam@?"), ("oc", "say", "cc_seam@?"),
                                       ("cxc2", "order", "cc_tcp@?"), ("oc", "say", "cc_tcp@?")])

    def test_a_1m_eng_seat_seams_at_350k_and_hands_off_at_450k_never_tcp(self):
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 34.9)])     # 349k
        self.assertEqual(self.said(), [])
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 36)])       # 360k
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 46)])       # 460k
        self.assertEqual(self.said(), [("cc5", "say", "cc_seam"), ("oc", "say", "cc_seam"),
                                       ("cc5", "order", "cc_tcp"), ("oc", "say", "cc_tcp")])
        seam, limit = self.bodies("cc5")
        self.assertIn("360k used (36% of its window)", seam)
        self.assertIn("hand off no later than 450k used", seam)
        self.assertIn("past the 450k hand-off point", limit)
        self.assertIn("write your handoff document and hand off now", limit)
        self.assertNotIn("TCP", seam + limit)
        self.assertNotIn("headroom", seam + limit)

    def test_a_row_with_no_window_still_fires_on_used(self):
        row = self.row("cc5", "ENG", "s-cc5", 1)
        row["context"].update(used=360_000, window=None, pct=None)
        self.watch.pass_([row])
        self.assertEqual(self.said(), [("cc5", "say", "cc_seam"), ("oc", "say", "cc_seam")])

    def test_an_unknown_used_never_fires(self):
        row = self.row("cc5", "ENG", "s-cc5", 1)
        row["context"].update(used=None, pct=95)
        self.watch.pass_([row])
        self.assertEqual(self.said(), [])

    def test_a_qc_chair_runs_the_eng_path(self):
        self.watch.pass_([self.row("occ", "QC", "s-occ", 91)])
        self.assertEqual(self.said(), [("occ", "order", "cc_tcp"), ("oc", "say", "cc_tcp")])

    def test_seam_and_limit_re_arm_after_each_compaction(self):
        """The one compaction is also the hand-off order (CC_MAX_COMPACTIONS 1); the re-armed notices still fire."""
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 40)])
        self.comps["s-cc5"] = 1
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20)])      # fresh after the compaction: only the order
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 40)])
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 91)])
        self.new_watch().pass_([self.row("cc5", "ENG", "s-cc5", 91)])   # a restart repeats nothing
        self.assertEqual(self.said(), [("cc5", "say", "cc_seam"), ("oc", "say", "cc_seam"),
                                       ("cc5", "order", "cc_compactions"), ("oc", "say", "cc_compactions"),
                                       ("cc5", "say", "cc_seam@1"), ("oc", "say", "cc_seam@1"),
                                       ("cc5", "order", "cc_tcp@1"), ("oc", "say", "cc_tcp@1")])
        self.assertIn("after 1 compaction(s)", self.bodies("cc5")[-1])

    def test_past_the_limit_first_marks_the_cycles_seam_and_sends_only_the_limit(self):
        self.comps["s-cc5"] = 2
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 91)])
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 40)])
        self.assertEqual(self.said(), [("cc5", "order", "cc_tcp@2"), ("oc", "say", "cc_tcp@2"),
                                       ("cc5", "order", "cc_compactions"), ("oc", "say", "cc_compactions")])

    def test_a_record_from_before_the_re_arm_is_still_honoured(self):
        """The old keys are the no-compaction keys, so a restart onto this build re-tells no live session."""
        (self.dir / "lifecycle.json").write_text('{"s-cc5": ["cc_seam", "cc_tcp"]}', encoding="utf-8")
        self.new_watch().pass_([self.row("cc5", "ENG", "s-cc5", 91)])
        self.assertEqual(self.said(), [])

    def test_an_unknown_compaction_count_is_its_own_key_and_says_so(self):
        self.watch = lifecycle.Watch(self.room, path=self.dir / "lifecycle.json", compactions=lambda p: None,
                                     clock=NOW.timestamp, cfg=CFG)
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 91)])
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 91)])
        self.assertEqual(self.said(), [("cc5", "order", "cc_tcp@?"), ("oc", "say", "cc_tcp@?")])
        self.assertIn("compaction count is unknown", self.bodies("cc5")[0])

    def test_val_seams_at_350k_and_hands_off_at_450k(self):
        self.watch.pass_([self.row("val", "VAL", "s-val", 36)])      # 360k
        self.watch.pass_([self.row("val", "VAL", "s-val", 46)])      # 460k
        self.assertEqual(self.said(), [("val", "say", "oc_seam"), ("val", "order", "oc_hard")])
        self.assertIn("limit 450k used", self.bodies("val")[1])

    def test_oc_seams_at_300k_and_hands_off_at_400k(self):
        """Owner room:131468: OC 300/400k."""
        self.watch.pass_([self.row("oc", "OC", "s-oc", 29.9)])
        self.assertEqual(self.said(), [])
        self.watch.pass_([self.row("oc", "OC", "s-oc", 30)])
        self.watch.pass_([self.row("oc", "OC", "s-oc", 40)])
        self.assertEqual(self.said(), [("oc", "say", "oc_seam"), ("oc", "order", "oc_hard")])
        self.assertIn("seam at 300k used", self.bodies("oc")[0])
        self.assertNotIn("turn", " ".join(self.bodies("oc")))


class Occ:
    """The occupancy the enforced handoff reads: the chair's workspace."""

    def __init__(self, ws):
        self.seating = types.SimpleNamespace(workspace=lambda chair: str(ws))

    def ref(self, chair, role="current"):
        return None                                   # no candidate booting: lifecycle._handing_off asks


class Reqs:
    """The request service the watch files into (oc#45): it records what was filed. Waiting for idle is its own job."""

    def __init__(self):
        self.calls = []

    def open_for(self, chair):
        return []                                     # no open request: lifecycle._handing_off asks

    def file(self, chair, source, doc):
        self.calls.append((chair, source, doc))
        return {"request": "rq-cc5-g1-0000", "state": "pending"}


class EnforcedHandoff(Rig):
    """oc room:4879 (the owner): at its first compaction (CC_MAX_COMPACTIONS 1, owner room:72791) a CC seat is HANDED OFF, not
    just told. The watch is a PRODUCER (oc#45): it
    files the chair's handoff request once the document exists, and the request starts the successor at idle."""

    def setUp(self):
        super().setUp()
        self.ws = self.dir / "work"
        self.ws.mkdir()
        self.room.occupancy = Occ(self.ws)
        self.room.requests = self.reqs = Reqs()
        self.comps["s-cc5"] = 1
        self.doc = self.ws / lifecycle.handoff_doc("cc5", "s-cc5")
        self.doc.parent.mkdir(parents=True)

    def test_handoff_names_keep_the_chair_and_full_session_id(self):
        first = lifecycle.handoff_doc("engi", "01a17904-1111-7111-8111-111111111111")
        second = lifecycle.handoff_doc("engi6", "01a17904-2222-7222-8222-222222222222")
        self.assertEqual(first, "_scratch/handoff/engi_01a17904-1111-7111-8111-111111111111.md")
        self.assertEqual(second, "_scratch/handoff/engi6_01a17904-2222-7222-8222-222222222222.md")
        self.assertNotEqual(first, second)

    def test_the_order_creates_the_chair_handoff_directory(self):
        self.doc.parent.rmdir()
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20)])
        self.assertTrue(self.doc.parent.is_dir())

    def test_a_room_chair_is_ordered_and_its_request_is_filed_once_the_doc_exists(self):
        rows = [self.row("cc5", "ENG", "s-cc5", 20)]
        self.watch.pass_(rows)
        self.assertEqual(self.said(), [("cc5", "order", "cc_compactions"), ("oc", "say", "cc_compactions")])
        order = [e for e in self.room.store.events.values() if e.get("kind") == "order"][0]
        self.assertIn(f"NOW as {os.path.normpath(str(self.doc))}:", order["body"], "the order names the absolute path (P54-12)")
        self.assertEqual(self.reqs.calls, [], "no document yet: nothing is filed")
        self.doc.write_text("done, open, watch out", encoding="utf-8")
        self.watch.pass_(rows)
        self.watch.pass_(rows)
        self.assertEqual(self.reqs.calls, [("cc5", "lifecycle", str(self.doc))], "filed once")
        self.assertEqual(self.said()[-1], ("oc", "say", "cc_handed_off"))

    def _own_workspaces(self):
        """An occupancy whose every chair has its OWN workspace, as a QCA or REV does (chairs/<id>/work, not the repo)."""
        self.room.occupancy = types.SimpleNamespace(
            seating=types.SimpleNamespace(workspace=lambda chair: str(self.dir / chair / "work")), ref=lambda *a, **k: None)

    def test_the_order_names_the_absolute_path_in_the_seats_own_workspace_for_every_role(self):
        """P54-12 (orch#541): a relative name left the seat to pick the base, and a QCA or REV is denied any write outside its own
        workspace. The path is built from the same seating.workspace as the order's mkdir, the later look-up and the fence."""
        self._own_workspaces()
        cfg = roomconfig.parse('''
[chairs.oc]
vendor = "claude"
roles = ["OC"]
walk = false

[chairs.engi]
vendor = "claude"
roles = ["ENG"]

[chairs.desk]
vendor = "claude"
roles = ["DESK"]

[chairs.qc_a]
vendor = "claude"
roles = ["QCA"]

[chairs.revw]
vendor = "claude"
roles = ["REV"]

[chairs.lead]
vendor = "claude"
roles = ["LEAD"]
''')
        seats = (("engi", "ENG"), ("desk", "DESK"), ("qc_a", "QCA"), ("revw", "REV"), ("lead", "LEAD"))
        for chair, _ in seats:
            self.comps[f"s-{chair}"] = 1
        watch = self.new_watch(cfg)
        watch.pass_([self.row(chair, role, f"s-{chair}", 20) for chair, role in seats])
        for chair, role in seats:
            with self.subTest(role=role):
                doc = lifecycle.handoff_doc(chair, f"s-{chair}")
                absolute = os.path.normpath(str(self.dir / chair / "work" / doc))
                body = self.bodies(chair)[0]
                self.assertIn(f"NOW as {absolute}:", body)
                self.assertNotIn(f"NOW as {doc}", body)
                self.assertTrue(pathlib.Path(absolute).parent.is_dir(), "the order's own mkdir made the folder it names")
                self.assertEqual(watch._pending()[chair]["doc"], doc, "the stored order keeps the relative name")
                with self.room.store.lock:
                    metas = [e["meta"] for e in self.room.store.events.values()
                             if e["to"] == [chair] and (e.get("meta") or {}).get("threshold") == "cc_compactions"]
                self.assertEqual([m["doc"] for m in metas], [doc], "the event keeps the relative name")

    def test_a_folder_that_cannot_be_made_still_gets_the_absolute_path_and_the_fallback_line(self):
        self._own_workspaces()
        work = self.dir / "cc5" / "work"
        work.mkdir(parents=True)
        (work / "_scratch").write_text("a file where the folder should be", encoding="utf-8")
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20)])
        body = self.bodies("cc5")[0]
        self.assertIn("Create _scratch/handoff/ in your own workspace if needed, then ", body)
        self.assertIn(f"NOW as {os.path.normpath(str(work / lifecycle.handoff_doc('cc5', 's-cc5')))}:", body)

    def test_a_relay_seat_is_still_given_the_relative_name(self):
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20, room_chair=False)])
        self.assertIn("NOW as _scratch/handoff/cc5_s-cc5.md:", self.bodies("cc5")[0])

    def test_a_document_older_than_the_order_is_not_the_handoff(self):
        self.doc.write_text("stale", encoding="utf-8")
        old = NOW.timestamp() - 3600
        import os
        os.utime(self.doc, (old, old))
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20)])
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20)])
        self.assertEqual(self.reqs.calls, [])

    def test_a_pending_old_order_keeps_its_stored_document_name_after_restart(self):
        rows = [self.row("cc5", "ENG", "s-cc5", 20)]
        self.watch.pass_(rows)
        old_doc = self.ws / "handoff_s-cc5.md"
        self.watch._set_pending("cc5", {"session_id": "s-cc5", "doc": old_doc.name,
                                        "ordered_at": NOW.timestamp()})
        old_doc.write_text("old order, still pending", encoding="utf-8")
        self.new_watch().pass_(rows)
        self.assertEqual(self.reqs.calls, [("cc5", "lifecycle", str(old_doc))])

    def test_a_chair_already_handed_off_another_way_is_done(self):
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20)])
        self.doc.write_text("x", encoding="utf-8")
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5-next", 1)])     # a new session holds the chair
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20)])
        self.assertEqual(self.reqs.calls, [])

    def test_a_relay_seat_gets_its_order_and_a_desk_line_since_only_the_owner_opens_its_window(self):
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20, room_chair=False)])
        self.assertEqual(self.said(), [("cc5", "say", "cc_compactions"), ("oc", "say", "cc_compactions"),
                                       ("jake", "ask", "cc_compactions")])
        self.assertEqual(self.reqs.calls, [])

    def test_a_room_chair_reading_vacant_at_its_compaction_is_ordered_for_the_room_to_start_its_successor_and_nothing_goes_on_the_desk(self):
        """P54-4 (the owner 1482507): the first passes after a restart read a room chair vacant until its shim re-attaches. The room starts that
        chair's successor, so the owner gets no line, and the OC is told even though no OC row is in the pass."""
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20, presence="vacant")])
        self.assertEqual(self.said(), [("cc5", "order", "cc_compactions"), ("oc", "say", "cc_compactions")])
        self.assertIn("the room starts your successor", self.bodies("cc5")[0])
        self.assertNotIn("The owner opens", self.bodies("cc5")[0])
        self.assertEqual(list(self.watch._pending()), ["cc5"], "the order is pending, so the room files the request when the chair is back")
        self.assertEqual([e for e in self.room.store.events.values() if e.get("kind") == "ask"], [])

    def test_the_request_waits_out_the_vacancy_and_is_filed_once_the_chair_is_seated_with_its_document(self):
        vacant = [self.row("cc5", "ENG", "s-cc5", 20, presence="vacant")]
        self.watch.pass_(vacant)
        self.doc.write_text("done, open, watch out", encoding="utf-8")
        self.watch.pass_(vacant)
        self.assertEqual(self.reqs.calls, [], "still vacant: the strict seated set files nothing")
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20)])
        self.assertEqual(self.reqs.calls, [("cc5", "lifecycle", str(self.doc))])

    def test_a_room_chair_working_on_the_relay_keeps_its_desk_line_since_only_jake_opens_its_window(self):
        self.watch.pass_([self.row("cc5", "ENG", "s-cc5", 20, presence="relay")])      # origin room, presence relay: cxw's shape
        self.assertEqual(self.said()[-1], ("jake", "ask", "cc_compactions"))
        self.assertEqual(list(self.watch._pending()), [])

    def test_oc_past_the_hard_limit_is_one_notice_and_one_desk_line(self):
        self.watch.pass_([self.row("oc", "OC", "s-oc", 55, room_chair=False)])   # past the seam and the handoff
        self.assertEqual(self.said(), [("oc", "say", "oc_hard"), ("jake", "ask", "oc_hard")])
        desk = [e for e in self.room.store.events.values() if e.get("kind") == "ask"][0]
        self.assertTrue(desk["body"].startswith("- A1: "))
        self.assertIn("550k used", desk["body"])

    def test_a_qc_chair_at_one_compaction_is_ordered_to_hand_off(self):
        self.comps["s-occ"] = 1
        self.watch.pass_([self.row("occ", "QC", "s-occ", 20)])
        self.assertEqual(self.said(), [("occ", "order", "cc_compactions"), ("oc", "say", "cc_compactions")])
        self.assertEqual(list(self.watch._pending()), ["occ"], "the room files its request once the document exists")

    def test_any_oc_compaction_goes_to_oc_and_the_desk(self):
        self.comps["s-oc"] = 1
        self.watch.pass_([self.row("oc", "OC", "s-oc", 10, room_chair=False)])
        self.assertEqual(self.said(), [("oc", "say", "oc_compaction"), ("jake", "ask", "oc_compaction")])


if __name__ == "__main__":
    unittest.main()
