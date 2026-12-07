"""P38: the Steward cockpit's top-bar data (room/steward_topbar.py): ingestion after a verified answer, the cache in the room's own log,
the one read, and the private route. A real store and log over a temp root; no network, no link, no probe.

    python -m unittest room.tests.test_steward_topbar
"""
import json
import pathlib
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import db, mcp, steward_export, steward_topbar as tb
from room.server import make_server
from room.steward_watch import Check, Watch
from room.store import Store

ARC = "T_arc"
RID = "a1" * 16
WEEK = {"id": "seven_day", "label": "Weekly", "minutes": 10080, "used_pct": 40.0, "resets_at": "2026-11-30T00:00:00Z"}
SESSION = {"id": "five_hour", "label": "Session", "minutes": 300, "used_pct": 9.0, "resets_at": "2026-11-24T22:00:00Z"}


def brief(ledger):
    return {"receipt": {"id": RID, "logged": True}, "data": {"room": {"room_id": "x"}, "ledger": ledger}}


def state(reporters):
    return {"receipt": {"id": RID, "logged": True}, "data": {"mode": "live", "usage": {"reporters": reporters}}}


def reporter(vid="claude", read_at="2026-11-24T20:00:00Z", windows=(WEEK, SESSION), **more):
    return {"id": vid, "label": vid.title(), "read_at": read_at, "windows": [dict(w) for w in windows], **more}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.now = 1000

    def ingest(self, room, endpoint, answer, receipt=RID):
        return tb.ingest(self.log, self.store, ARC, room, endpoint, receipt, answer, wall=lambda: self.now)

    def samples(self):
        return [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == tb.EVENT]


class Ingest(Base):
    def test_a_verified_ledger_answer_is_one_small_system_sample_with_its_own_time(self):
        self.assertIsNone(self.ingest("jade", "brief", brief({"total": 10, "done": 4, "deferred": 2})))
        (ev,) = self.samples()
        self.assertEqual((ev["kind"], ev["meta"]["room"], ev["meta"]["sampled_at"], ev["meta"]["fields"]),
                         ("system", "jade", 1000, {"ledger": {"total": 10, "done": 4, "deferred": 2}}))

    def test_a_room_that_sends_no_such_field_leaves_no_sample_and_is_absent_never_zero(self):
        for endpoint, answer in (("brief", brief(None)), ("state", state(None)), ("brief", {"receipt": {"id": RID}, "data": {}})):
            self.assertIsNone(self.ingest("old", endpoint, answer))
        self.assertEqual(self.samples(), [])
        self.assertEqual(tb.view(self.store)["projects"], [])

    def test_an_unknown_malformed_or_impossible_reply_creates_no_data(self):
        for bad in ({"unknown": "phases could not be built"}, {"total": 3, "done": 3, "deferred": 1}, {"total": -1, "done": 0, "deferred": 0},
                    {"total": 2, "done": 1}, {"total": True, "done": 0, "deferred": 0}, {"total": "9", "done": 0, "deferred": 0}, "junk"):
            with self.subTest(bad=bad):
                self.assertIsNone(self.ingest("jade", "brief", brief(bad)))
        for bad in ({"unknown": "the usage meter has not been read yet"}, {"reporters": "x"}, {"error": "not read yet"}):
            with self.subTest(bad=bad):
                self.assertIsNone(self.ingest("jade", "state", {"receipt": {"id": RID}, "data": {"usage": bad}}))
        self.assertEqual(self.samples(), [])

    def test_only_brief_and_state_and_only_a_room_id_are_ingested(self):
        self.assertIsNone(self.ingest("jade", "read", brief({"total": 1, "done": 0, "deferred": 0})))
        self.assertIsNone(self.ingest("not a room!", "brief", brief({"total": 1, "done": 0, "deferred": 0})))
        self.assertEqual(self.samples(), [])

    def test_stored_usage_keeps_the_whitelist_only_and_the_refresh_marker(self):
        junk = reporter("codex", refresh="on_turn", source="eng3's rollout", plan="plus", token="k" * 40)
        junk["windows"].append({"id": "x", "minutes": 60})                   # no used share: dropped
        self.ingest("jade", "state", state([junk, {"label": "no id", "windows": [WEEK]}, reporter("nowin", windows=())]))
        (ev,) = self.samples()
        (got,) = ev["meta"]["fields"]["usage"]["reporters"]
        self.assertEqual(got, {"id": "codex", "label": "Codex", "read_at": "2026-11-24T20:00:00Z", "refresh": "on_turn",
                               "windows": [WEEK, SESSION]})

    def test_a_failed_append_is_named_and_raises_nothing(self):
        with mock.patch.object(db, "record", side_effect=OSError("disk")):
            why = self.ingest("jade", "brief", brief({"total": 1, "done": 0, "deferred": 0}))
        self.assertEqual(why, "the ledger sample of jade was not recorded (OSError)")


class Hook(Base):
    """mcp._steward_result: the sample is taken after the receipt echo and only then."""

    def setUp(self):
        super().setUp()
        self.room = mcp.Room(self.store, self.log, ARC)

    def result(self, answer, endpoint="brief"):
        return self.room._steward_result("room_brief", "jade", endpoint, RID, endpoint, lambda: (200, answer, RID))

    def test_an_echoed_answer_is_ingested_and_the_read_result_is_unchanged(self):
        out = self.result(brief({"total": 5, "done": 1, "deferred": 1}))
        self.assertEqual((out["room"], out["answer"]["data"]["ledger"]), ("jade", {"total": 5, "done": 1, "deferred": 1}))
        self.assertNotIn("topbar_sample", out)
        self.assertEqual(tb.view(self.store)["projects"][0]["total"], 5)

    def test_a_200_without_the_echo_is_refused_and_ingests_nothing(self):
        wrong = brief({"total": 5, "done": 1, "deferred": 1})
        wrong["receipt"]["id"] = "b2" * 16
        with self.assertRaises(mcp.ToolError):
            self.result(wrong)
        self.assertEqual(self.samples(), [])

    def test_a_failed_sample_append_is_said_beside_the_verified_read(self):
        with mock.patch.object(db, "record", side_effect=OSError("disk")):
            out = self.result(brief({"total": 5, "done": 1, "deferred": 1}))
        self.assertEqual(out["answer"]["data"]["ledger"]["total"], 5)
        self.assertEqual(out["topbar_sample"], "the ledger sample of jade was not recorded (OSError)")


class View(Base):
    def test_projects_hold_each_rooms_last_ledger_with_its_own_time_and_a_dormant_one_stays(self):
        self.ingest("jade", "brief", brief({"total": 10, "done": 4, "deferred": 2}))
        self.now = 2000
        self.ingest("jade", "brief", brief({"total": 12, "done": 6, "deferred": 2}))
        self.now = 1500
        self.ingest("demo", "brief", brief({"total": 0, "done": 0, "deferred": 0}))
        self.assertEqual(tb.view(self.store)["projects"], [
            {"room": "demo", "sampled_at": 1500, "total": 0, "done": 0, "deferred": 0},
            {"room": "jade", "sampled_at": 2000, "total": 12, "done": 6, "deferred": 2}])

    def test_the_cache_survives_a_restart_replayed_from_the_log(self):
        self.ingest("jade", "brief", brief({"total": 10, "done": 4, "deferred": 2}))
        self.ingest("jade", "state", state([reporter()]))
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual(tb.view(fresh), tb.view(self.store))
        self.assertEqual(tb.view(fresh)["projects"][0]["sampled_at"], 1000)

    def test_usage_is_one_reporter_per_vendor_from_the_freshest_read_with_weekly_windows_only(self):
        self.ingest("jade", "state", state([reporter("claude", "2026-11-24T20:00:00Z"), reporter("codex", "2026-11-24T19:00:00Z", refresh="on_turn")]))
        newer = dict(WEEK, used_pct=55.0)
        self.now = 2000
        self.ingest("demo", "state", state([reporter("claude", "2026-11-24T21:00:00Z", windows=(newer, SESSION))]))
        self.now = 3000
        self.ingest("old", "state", state([reporter("claude", "2026-11-24T08:00:00Z", windows=(dict(WEEK, used_pct=1.0),))]))
        got = {r["id"]: r for r in tb.view(self.store)["usage"]["reporters"]}
        self.assertEqual(sorted(got), ["claude", "codex"])
        self.assertEqual((got["claude"]["room"], got["claude"]["sampled_at"], got["claude"]["read_at"], got["claude"]["windows"]),
                         ("demo", 2000, "2026-11-24T21:00:00Z", [newer]))
        self.assertEqual((got["codex"]["room"], got["codex"]["refresh"], got["codex"]["windows"]), ("jade", "on_turn", [WEEK]))

    def test_a_reporter_with_no_weekly_window_and_a_room_with_no_reporters_are_absent_not_zero(self):
        self.ingest("jade", "state", state([reporter("claude", windows=(SESSION,))]))
        self.ingest("demo", "state", state([]))
        self.assertEqual(tb.view(self.store)["usage"], {"reporters": []})

    def test_the_view_runs_no_check_and_sends_nothing(self):
        def boom():
            raise AssertionError("a probe ran at read time")
        watch = Watch([Check("memory", boom, 300), Check("disk", boom, 300)], self.log, self.store, ARC, boom, wall=lambda: 7)
        watch.samples["memory"] = {"at": 5, "status": "ok", "readings": [{"key": "tsar_ws", "value": 1, "threshold": 2, "below": False}]}
        watch.samples["other"] = {"at": 5, "status": "ok", "readings": []}
        out = tb.view(self.store, watch)
        self.assertEqual(out["memory"]["at"], 5)
        self.assertNotIn("disk", out)                       # no scheduled pass yet: unavailable, not guessed
        self.assertNotIn("other", out)
        self.assertEqual(self.samples(), [])
        self.assertEqual(tb.view(self.store, None), {"usage": {"reporters": []}, "projects": []})


def pushrow(n, ts="2026-11-24T22:00:00Z", **more):
    return {"id": f"room:{n}", "ts": ts, "event": "push_broker", "chair": "dsk", "destination": "o/r", "commit_oid": "abcdef012345",
            "ref": "refs/heads/main", "status": "accepted", "attempt_id": "8bf4df6b", **more}


def pushed(rows, more=0, **extra):
    return {"receipt": {"id": RID, "logged": True}, "data": {"arc": "x", "rows": rows, "more": more, "problems": [], **extra}}


def control(**over):
    """A room's push control as the room sends it (2a)."""
    return {"state": "observed", "reason": None, "age_s": 4.0, "asks": {"a" * 32: "room:5"},
            "data": {"broker_now": 1000.0, "grant": None, "pending_omitted": 0,
                     "pending": [{"request_id": "a" * 32, "destination": "o/r", "commit_oid": "a" * 40, "expires_utc": 2000.0}]}, **over}


class IngestPush(Base):
    """P36-26: a verified room_read(push) answer becomes that room's push-log sample, and only a usable one does."""

    def push(self, room, answer, **kw):
        return tb.ingest_push(self.log, self.store, ARC, room, RID, answer, wall=lambda: self.now, **kw)

    def test_a_valid_control_and_its_read_time_ride_the_sample_with_the_controls_own_time(self):
        self.assertIsNone(self.push("jade", pushed([pushrow(1)], control=control()), read_s=0.4))
        (ev,) = self.samples()
        self.assertEqual((ev["meta"]["control_at"], ev["meta"]["sampled_at"], ev["meta"]["fields"]["read_s"]), (1000, 1000, 0.4))
        self.assertEqual(ev["meta"]["fields"]["control"], steward_export.project_control(control()))

    def test_no_read_time_a_malformed_control_or_none_at_all_stores_the_rows_and_no_control_time(self):
        for kw, ctl in (({}, control()), ({"read_s": -1}, control()), ({"read_s": True}, control()), ({"read_s": float("inf")}, control()),
                        ({"read_s": 0.1}, control(state="bogus")), ({"read_s": 0.1}, None)):
            with self.subTest(kw=kw, control=ctl):
                self.push("jade", pushed([pushrow(1)], **({} if ctl is None else {"control": ctl})), **kw)
                ev = self.samples()[-1]
                self.assertEqual((set(ev["meta"]["fields"]), "control_at" in ev["meta"]), ({"push"}, False))

    def test_a_verified_push_answer_is_one_sample_with_its_rows_and_its_own_time(self):
        self.assertIsNone(self.push("jade", pushed([pushrow(2), pushrow(1)], more=4)))
        (ev,) = self.samples()
        self.assertEqual((ev["meta"]["kind"], ev["meta"]["room"], ev["meta"]["sampled_at"]), (tb.PUSH_KIND, "jade", 1000))
        self.assertEqual(ev["meta"]["fields"], {"push": {"rows": [pushrow(2), pushrow(1)], "more": 4}})

    def test_a_valid_empty_answer_is_a_real_no_pushes_sample(self):
        self.assertIsNone(self.push("demo", pushed([])))
        (ev,) = self.samples()
        self.assertEqual(ev["meta"]["fields"], {"push": {"rows": [], "more": 0}})

    def test_a_malformed_unknown_or_unusable_answer_creates_no_sample_not_an_empty_one(self):
        bad = [{"unknown": "no push history"}, {"rows": "x", "more": 0}, {"rows": []}, {"rows": [], "more": -1}, {"rows": [], "more": True},
               {"rows": [], "more": "0"}, {"rows": [{"id": "room:1"}, {"ts": "2026-11-24T22:00:00Z"}, "junk", None], "more": 0}, None, "junk"]
        for data in bad:
            with self.subTest(data=data):
                self.assertIsNone(self.push("jade", {"receipt": {"id": RID}, "data": data}))
        self.assertIsNone(self.push("jade", None))
        self.assertEqual(self.samples(), [])

    def test_only_the_whitelisted_fields_survive_and_a_row_with_no_id_or_time_is_dropped(self):
        junk = pushrow(3, token="k" * 40, body="chat", reason="x" * 400, status="not a valid id!")
        self.push("jade", pushed([junk, {"id": "room:9"}, pushrow(2)]))
        (ev,) = self.samples()
        (first, second) = ev["meta"]["fields"]["push"]["rows"]
        self.assertEqual(sorted(first), sorted(set(pushrow(3)) - {"status"} | {"reason"}))      # a bad status is omitted, an overlong reason is clipped
        self.assertEqual((len(first["reason"]), second), (300, pushrow(2)))

    def test_rows_past_the_cap_are_cut_and_stay_counted_in_more(self):
        self.push("jade", pushed([pushrow(n) for n in range(25)], more=3))
        (ev,) = self.samples()
        self.assertEqual((len(ev["meta"]["fields"]["push"]["rows"]), ev["meta"]["fields"]["push"]["more"]), (tb.PUSH_ROWS_MAX, 8))

    def test_a_non_room_id_and_a_failed_append_are_handled_without_raising(self):
        self.assertIsNone(self.push("not a room!", pushed([pushrow(1)])))
        self.assertEqual(self.samples(), [])
        with mock.patch.object(db, "record", side_effect=OSError("disk")):
            why = self.push("jade", pushed([pushrow(1)]))
        self.assertEqual(why, "the push sample of jade was not recorded (OSError)")


class PushHook(Base):
    """mcp._room_read: the push sample is taken after the receipt echo, and only for a push read."""

    def setUp(self):
        super().setUp()
        self.room = mcp.Room(self.store, self.log, ARC)

    def read(self, kind, answer):
        with mock.patch.object(self.room, "_steward_gate"), mock.patch.object(mcp.steward_link, "call", return_value=(200, answer, RID)):
            return self.room._room_read(None, {"room": "jade", "kind": kind, "receipt_id": RID})

    def test_an_echoed_push_read_is_sampled_and_the_read_result_is_unchanged(self):
        out = self.read("push", pushed([pushrow(1)]))
        self.assertEqual(out["answer"]["data"]["rows"], [pushrow(1)])
        self.assertNotIn("topbar_sample", out)
        self.assertEqual(tb.pushlog_view(self.store)["rows"][0]["room"], "jade")

    def test_the_tool_path_times_its_own_read_and_stores_it_beside_the_control(self):
        self.read("push", pushed([pushrow(1)], control=control()))
        (got,) = tb.pushlog_view(self.store)["control"]
        self.assertEqual((got["room"], got["state"]), ("jade", "observed"))
        self.assertTrue(isinstance(got["read_s"], float) and 0 <= got["read_s"] < 5)

    def test_another_read_kind_and_a_room_push_answer_are_never_sampled_as_a_push_log(self):
        self.read("rows", pushed([pushrow(1)]))
        self.assertEqual(self.samples(), [])
        self.assertIsNone(self.ingest("jade", "push", pushed([pushrow(1)])))              # the link endpoint a room_push uses
        self.assertEqual(self.samples(), [])

    def test_a_200_without_the_echo_is_refused_and_samples_nothing(self):
        wrong = pushed([pushrow(1)])
        wrong["receipt"]["id"] = "b2" * 16
        with self.assertRaises(mcp.ToolError):
            self.read("push", wrong)
        self.assertEqual(self.samples(), [])

    def test_a_failed_append_is_said_beside_the_verified_read(self):
        with mock.patch.object(db, "record", side_effect=OSError("disk")):
            out = self.read("push", pushed([pushrow(1)]))
        self.assertEqual(out["answer"]["data"]["rows"], [pushrow(1)])
        self.assertEqual(out["topbar_sample"], "the push sample of jade was not recorded (OSError)")


class PushLog(Base):
    def push(self, room, rows, more=0):
        return tb.ingest_push(self.log, self.store, ARC, room, RID, pushed(rows, more), wall=lambda: self.now)

    def test_rows_merge_newest_event_first_by_the_events_own_time_never_the_sample_time(self):
        self.push("jade", [pushrow(5, "2026-11-24T20:00:00Z")])
        self.now = 2000
        self.push("demo", [pushrow(2, "2026-11-24T22:00:00Z"), pushrow(1, "2026-11-24T21:00:00Z")])
        self.now = 3000
        self.push("old", [pushrow(9, "2026-11-24T08:00:00Z")])
        got = tb.pushlog_view(self.store)
        self.assertEqual([(r["room"], r["id"], r["sampled_at"]) for r in got["rows"]],
                         [("demo", "room:2", 2000), ("demo", "room:1", 2000), ("jade", "room:5", 1000), ("old", "room:9", 3000)])

    def test_a_rooms_newer_sample_replaces_its_older_one(self):
        self.push("jade", [pushrow(1)])
        self.now = 2000
        self.push("jade", [pushrow(7, "2026-11-24T23:00:00Z")])
        got = tb.pushlog_view(self.store)
        self.assertEqual([r["id"] for r in got["rows"]], ["room:7"])
        self.assertEqual(got["rooms"], [{"room": "jade", "sampled_at": 2000, "rows": 1, "more": 0}])

    def test_an_empty_room_is_listed_as_read_and_a_room_never_read_is_absent(self):
        self.push("demo", [])
        self.push("jade", [pushrow(1)], more=6)
        got = tb.pushlog_view(self.store)
        self.assertEqual(got["rooms"], [{"room": "demo", "sampled_at": 1000, "rows": 0, "more": 0},
                                        {"room": "jade", "sampled_at": 1000, "rows": 1, "more": 6}])
        self.assertEqual(tb.pushlog_view(Store()), {"rows": [], "cut": 0, "limit": tb.PUSHLOG_MAX, "rooms": [], "control": []})

    def test_the_merged_log_is_cut_at_its_cap_and_says_how_many_rows_it_dropped(self):
        for i in range(6):
            self.push(f"room{i}", [pushrow(n, f"2026-11-24T{10 + i}:00:{n:02d}Z") for n in range(20)])
        got = tb.pushlog_view(self.store)
        self.assertEqual((len(got["rows"]), got["cut"], got["limit"]), (tb.PUSHLOG_MAX, 20, tb.PUSHLOG_MAX))
        self.assertEqual(got["rows"][0]["room"], "room5")                       # the newest events survive the cut

    def test_the_log_survives_a_restart_and_leaves_the_top_bar_view_alone(self):
        self.push("jade", [pushrow(1)])
        self.ingest("jade", "brief", brief({"total": 1, "done": 0, "deferred": 0}))
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual(tb.pushlog_view(fresh), tb.pushlog_view(self.store))
        self.assertEqual(tb.view(self.store), {"usage": {"reporters": []}, "projects": [
            {"room": "jade", "sampled_at": 1000, "total": 1, "done": 0, "deferred": 0}]})

    def test_a_later_read_with_a_malformed_control_leaves_the_earlier_control_and_its_time(self):
        tb.ingest_push(self.log, self.store, ARC, "jade", RID, pushed([pushrow(1)], control=control()), wall=lambda: 1000, read_s=0.5)
        tb.ingest_push(self.log, self.store, ARC, "jade", RID, pushed([pushrow(2, "2026-11-24T23:00:00Z")], control=control(state="bogus")),
                       wall=lambda: 2000, read_s=0.5)
        got = tb.pushlog_view(self.store)
        self.assertEqual([r["id"] for r in got["rows"]], ["room:2"])                       # the rows are the newer read's
        self.assertEqual(got["rooms"][0]["sampled_at"], 2000)
        self.assertEqual(got["control"], [{"room": "jade", "sampled_at": 1000, "read_s": 0.5, **steward_export.project_control(control())}])

    def test_each_rooms_newest_control_is_listed_a_room_that_sent_none_is_absent_and_it_survives_a_restart(self):
        tb.ingest_push(self.log, self.store, ARC, "jade", RID, pushed([pushrow(1)], control=control()), wall=lambda: 1000, read_s=0.5)
        tb.ingest_push(self.log, self.store, ARC, "demo", RID, pushed([pushrow(2)]), wall=lambda: 1000, read_s=0.5)         # an older room: no control
        tb.ingest_push(self.log, self.store, ARC, "jade", RID, pushed([pushrow(3)], control=control(age_s=9.0)), wall=lambda: 1060, read_s=1.25)
        got = tb.pushlog_view(self.store)["control"]
        self.assertEqual([(c["room"], c["sampled_at"], c["read_s"], c["age_s"]) for c in got], [("jade", 1060, 1.25, 9.0)])
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual(tb.pushlog_view(fresh), tb.pushlog_view(self.store))

    def test_a_stored_control_of_the_wrong_shape_or_without_a_read_time_is_skipped_not_served(self):
        for fields in ({"push": {"rows": [], "more": 0}, "control": {"state": "bogus"}, "read_s": 1.0},
                       {"push": {"rows": [], "more": 0}, "control": control(), "read_s": "1"}):
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="x",
                      meta={"event": tb.EVENT, "room": "bad", "kind": tb.PUSH_KIND, "sampled_at": 5, "control_at": 5, "fields": fields})
        self.assertEqual(tb.pushlog_view(self.store)["control"], [])

    def test_a_stored_sample_of_the_wrong_shape_is_skipped_not_served(self):
        self.push("jade", [pushrow(1)])
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="x",
                  meta={"event": tb.EVENT, "room": "bad", "kind": tb.PUSH_KIND, "sampled_at": 5, "fields": {"push": {"rows": "x", "more": 0}}})
        self.assertEqual([r["room"] for r in tb.pushlog_view(self.store)["rooms"]], ["jade"])


class Route(unittest.TestCase):
    def setUp(self):
        srv = make_server(Store(), "t", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.srv, self.url = srv, f"http://127.0.0.1:{srv.server_address[1]}"
        self.steward = mock.patch("room.steward_link._steward", return_value=types.SimpleNamespace(is_steward_room=lambda: True))

    def get(self, path="/api/steward/topbar", token=True):
        request = urllib.request.Request(self.url + path, headers={"X-Room-Token": self.srv.token} if token else {})
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    def test_it_needs_the_room_token_and_is_the_steward_rooms_alone(self):
        self.assertEqual(self.get(token=False)[0], 403)
        self.assertEqual(self.get()[0], 404)                # this room is not the steward room

    def test_the_steward_room_serves_the_caches_and_refuses_a_query(self):
        watch = Watch([], None, self.srv.store, ARC, None)
        watch.samples["memory"] = {"at": 5, "status": "ok", "readings": []}
        self.srv.room = types.SimpleNamespace(watch=watch)
        with self.steward:
            status, body = self.get()
            self.assertEqual((status, body), (200, {"memory": {"at": 5, "status": "ok", "readings": []}, "usage": {"reporters": []}, "projects": []}))
            self.assertEqual(self.get("/api/steward/topbar?room=jade")[0], 400)

    def test_a_pushlog_read_stamps_the_page_lease_only_when_it_passed_the_gates(self):
        """P36-26 2b: the collector pulls only while a page reads; a refused or wrong-room read is not a page."""
        self.srv.room = types.SimpleNamespace()
        self.assertEqual(self.get("/api/steward/pushlog", token=False)[0], 403)
        self.assertEqual(self.get("/api/steward/pushlog")[0], 404)                        # this room is not the steward room
        with self.steward:
            self.assertEqual(self.get("/api/steward/pushlog?room=jade")[0], 400)
            self.assertIsNone(getattr(self.srv, "pushlog_seen", None))
            before = time.monotonic()
            self.assertEqual(self.get("/api/steward/pushlog")[0], 200)
        self.assertGreaterEqual(self.srv.pushlog_seen, before)

    def test_the_push_log_has_the_same_gates_and_serves_the_cache_only(self):
        self.assertEqual(self.get("/api/steward/pushlog", token=False)[0], 403)
        self.assertEqual(self.get("/api/steward/pushlog")[0], 404)                  # this room is not the steward room
        self.srv.room = types.SimpleNamespace()
        log_dir = tempfile.TemporaryDirectory()
        self.addCleanup(log_dir.cleanup)
        log = db.Log(pathlib.Path(log_dir.name) / "room.db")
        self.addCleanup(log.close)
        tb.ingest_push(log, self.srv.store, ARC, "jade", RID, pushed([pushrow(1)], more=2), wall=lambda: 1000)
        with self.steward:
            status, body = self.get("/api/steward/pushlog")
            self.assertEqual(status, 200)
            self.assertEqual((body["rows"], body["cut"], body["rooms"]),
                             ([{**pushrow(1), "room": "jade", "sampled_at": 1000}], 0, [{"room": "jade", "sampled_at": 1000, "rows": 1, "more": 2}]))
            self.assertEqual(self.get("/api/steward/pushlog?room=jade")[0], 400)


if __name__ == "__main__":
    unittest.main()
