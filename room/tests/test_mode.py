"""P11-5, the room's mode: Live, Away, Dormant (oc rulings room:176898, 177011): the file, the gates, the tool, the route.

    python -m unittest room.tests.test_mode
"""
import json
import pathlib
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from unittest import mock

from room import bridge, db, fable, mcp, mode, pager, roomconfig, silence
from room.server import make_server
from room.store import Store

ARC = "T_arc"
MIN = 60
SEATED = datetime(2026, 9, 22, 12, 0, tzinfo=timezone.utc).timestamp()


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "oc": roomconfig.Chair("claude", roles=("OC",), arc=ARC), "c1": roomconfig.Chair("claude", roles=("ENG",))}))
        self.addCleanup(roomconfig.freeze, was)
        self.path = self.tmp / "mode.json"
        self.mode = mode.Mode(self.store, self.log, ARC, path=self.path)
        sp = mock.patch.object(silence, "PATH", self.tmp / "silence.json")
        sp.start()
        self.addCleanup(sp.stop)
        self.addCleanup(setattr, db, "JAKE_MAIL", db.JAKE_MAIL)

    def events(self, event):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == event]


class ModeFile(Rig):
    def test_no_file_is_live_and_a_change_is_stored_read_back_and_recorded_once(self):
        self.assertEqual((self.mode.name(), self.mode.get()["source"]), ("live", "default"))
        echo = self.mode.set("away", "oc")
        self.assertEqual((echo["mode"], echo["by"], echo["source"]), ("away", "oc", "state"))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["mode"], "away")
        self.mode.set("away", "jake")                                   # the mode already held: nothing written or recorded
        (ev,) = self.events("mode")
        self.assertEqual((ev["meta"]["was"], ev["meta"]["mode"], ev["meta"]["by"]), ("live", "away", "oc"))

    def test_a_damaged_file_reads_as_live_with_the_error_named_never_as_dormant(self):
        for text in ("{not json", "null", "5", "[]", json.dumps({"mode": "dormant"}), json.dumps({"mode": "sleep", "since": 1, "by": "x"})):
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8")
                self.mode._seen = None
                got = self.mode.get()
                self.assertEqual((got["mode"], got["source"]), ("live", "error"))
                self.assertIn("mode.json", got["error"])

    def test_a_transient_read_failure_is_not_cached_so_the_next_pass_sees_the_dormant_file(self):
        self.mode.set("dormant", "oc")
        self.mode._seen = None
        real, calls = mode._read, []

        def flaky(path):
            calls.append(path)
            if len(calls) == 1:
                raise PermissionError("locked by a scanner")
            return real(path)
        with mock.patch.object(mode, "_read", flaky):
            first, second = self.mode.get(), self.mode.get()
        self.assertEqual((first["mode"], first["source"]), ("live", "error"))
        self.assertEqual((second["mode"], second["source"]), ("dormant", "state"))

    def test_a_caller_cannot_change_the_mode_by_editing_what_get_returned(self):
        self.mode.set("away", "oc")
        self.mode.get()["mode"] = "dormant"
        self.assertEqual(self.mode.name(), "away")
        self.mode.get()["mode"] = "dormant"                             # the cached read too, not only the first
        self.assertEqual(self.mode.name(), "away")

    def test_live_over_a_missing_file_writes_it_and_records_live_to_live(self):
        echo = self.mode.set("live", "oc")
        self.assertEqual((echo["source"], self.path.exists()), ("state", True))
        (ev,) = self.events("mode")
        self.assertEqual((ev["meta"]["was"], ev["meta"]["mode"]), ("live", "live"))

    def test_the_mode_event_is_published_under_the_lock(self):
        held = []       # db.record publishes its own append through the same call: only the mode publish counts
        with mock.patch.object(self.store, "publish", lambda name, data: name == "mode" and held.append(self.mode._lock.locked())):
            self.mode.set("away", "oc")
        self.assertEqual(held, [True])

    def test_a_bad_mode_or_a_missing_actor_is_refused_and_writes_nothing(self):
        for mode_, by in (("sleep", "oc"), (None, "oc"), ("away", ""), ("away", None)):
            with self.subTest(mode=mode_, by=by), self.assertRaises(ValueError):
                self.mode.set(mode_, by)
        self.assertFalse(self.path.exists())

    def test_the_owner_mail_in_dormant_flips_to_live_first_and_in_away_changes_nothing(self):
        db.JAKE_MAIL = self.mode.jake_mail
        self.mode.set("dormant", "oc")
        db.record(self.log, self.store, frm="jake", to=["oc"], kind="say", arc=ARC, body="I'm back")
        self.assertEqual((self.mode.name(), self.mode.get()["by"]), ("live", "jake"))
        ids = [e["id"] for e in self.store.events.values()]
        self.assertLess(ids.index(self.events("mode")[-1]["id"]), len(ids) - 1)      # the flip is before the owner's mail
        self.mode.set("away", "oc")
        db.record(self.log, self.store, frm="jake", to=["oc"], kind="say", arc=ARC, body="still away")
        self.assertEqual(self.mode.name(), "away")


class Gates(Rig):
    def order(self, frm="oc", body="go"):
        return db.record(self.log, self.store, frm=frm, to=["c1"], kind="order" if frm != "jake" else "say", arc=ARC, body=body)

    def waker(self, typed):
        return bridge.Waker(lambda chair, text: typed.append(text) or {}, mode=self.mode.name)

    def test_dormant_holds_a_chairs_mail_and_live_wakes_it_once(self):
        typed = []
        w = self.waker(typed)
        self.mode.set("dormant", "oc")
        self.order()
        w.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual(typed, [])
        self.mode.set("live", "jake")
        w.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        w.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual(len(typed), 1)

    def test_dormant_still_wakes_for_the_owners_own_mail(self):
        typed = []
        self.mode.set("dormant", "oc")
        self.order(frm="jake", body="wake up")
        self.waker(typed).pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual(len(typed), 1)

    def alarm(self, now, name=None):
        return silence.Silence(self.store, self.log, ARC, reachable=lambda c: c == "oc", now=lambda: now[0],
                               mode=name or self.mode.name)

    def stamp(self, ev, at):
        self.store.events[ev["id"]]["ts"] = silence._iso(at)          # the log stamps real seconds; a test places it

    def test_dormant_silences_the_alarm(self):
        self.mode.set("dormant", "oc")
        self.assertIsNone(self.alarm([time.time() + 3 * 60 * MIN]).pass_())
        self.assertEqual(self.events("silence_summary"), [])

    def test_away_wakes_every_thirty_minutes_while_quiet_and_a_restart_adds_no_burst(self):
        self.mode.set("away", "oc")
        t0 = time.time()
        now = [t0 + 31 * MIN + 1]
        first = self.alarm(now).pass_()
        self.assertEqual(first["to"], ["oc"])
        self.stamp(first, now[0])
        now[0] += 10 * MIN
        self.assertIsNone(self.alarm(now).pass_())                      # a new instance, as after a restart: still inside the tick
        now[0] += 21 * MIN
        second = self.alarm(now).pass_()
        self.assertIsNotNone(second)
        self.stamp(second, now[0])
        self.assertIsNone(self.alarm(now).pass_())
        self.assertEqual(len(self.events("silence_summary")), 2)

    def test_live_still_wakes_once_per_episode(self):
        t0 = time.time()
        now = [t0 + 31 * MIN + 1]
        first = self.alarm(now).pass_()
        self.stamp(first, now[0])
        now[0] += 40 * MIN
        self.assertIsNone(self.alarm(now).pass_())

    def test_dormant_stops_the_pager(self):
        p = pager.Pager(self.store, self.log, ARC, ready=lambda: True, mode=lambda: "dormant")
        with mock.patch.object(p, "_record") as rec:
            self.assertEqual(p.pass_(), 0)
        rec.assert_not_called()

    def test_dormant_holds_a_queued_review_until_live_but_a_decline_is_not_held(self):
        calls = []
        fake = fable.Fable.__new__(fable.Fable)
        fake.room = mock.Mock(mode=self.mode)
        fake._step = lambda ev: calls.append(ev["meta"]["op"])
        fake._qlock, fake._held, fake._behind = threading.Lock(), {"room:1", "room:2"}, False
        fake._hydrate = {"room:1": {"meta": {"op": "decline"}}, "room:2": {"meta": {"op": "approve"}}}.__getitem__
        self.mode.set("dormant", "oc")
        with mock.patch.object(fable, "DORMANT_POLL_S", 0.01):
            fake.work = __import__("queue").Queue()
            fake.work.put("room:1")
            fake.work.put("room:2")
            threading.Thread(target=fake._loop, daemon=True).start()
            time.sleep(0.3)
            self.assertEqual(calls, ["decline"])
            self.mode.set("live", "oc")
            for _ in range(100):
                if len(calls) == 2:
                    break
                time.sleep(0.02)
        self.assertEqual(calls, ["decline", "approve"])


class Surface(Rig):
    def setUp(self):
        super().setUp()
        self.room = mcp.Room(self.store, self.log, ARC)
        self.room.mode = self.mode

    def call(self, name, args, chair):
        r = mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                          "params": {"name": name, "arguments": args}})["result"]
        return r["content"][0]["text"] if r["isError"] else r["structuredContent"]

    def test_everyone_reads_the_mode_and_only_an_oc_changes_it_with_its_name_recorded(self):
        self.assertEqual(self.call("mode", {}, "c1")["mode"], "live")
        self.assertIn("only an OC", self.call("mode", {"mode": "away"}, "c1"))
        self.assertEqual(self.mode.name(), "live")
        self.assertEqual(self.call("mode", {"mode": "dormant"}, "oc")["by"], "oc")
        self.assertIn("one of", self.call("mode", {"mode": "sleep"}, "oc"))
        self.assertEqual(self.call("status", {}, "c1")["mode"]["mode"], "dormant")

    def test_the_inbox_names_the_mode_only_when_it_is_not_live(self):
        self.assertNotIn("mode", self.call("inbox", {}, "c1"))
        self.mode.set("away", "oc")
        self.assertEqual(self.call("inbox", {}, "c1")["mode"], "away")


class Route(Rig):
    def setUp(self):
        super().setUp()
        self.room = mcp.Room(self.store, self.log, ARC)
        self.room.mode = self.mode
        self.srv = make_server(self.store, "tok", port=0, room=self.room)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def request(self, path, body=None, origin=True):
        headers = {"Content-Type": "application/json", "X-Room-Token": "tok"}
        if origin:
            headers["Origin"] = self.url
        req = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_the_slider_posts_a_mode_and_state_carries_the_echo(self):
        self.assertEqual(self.request("/api/state")[1]["mode"]["mode"], "live")
        code, echo = self.request("/api/mode", {"mode": "dormant"})
        self.assertEqual((code, echo["mode"], echo["by"]), (200, "dormant", "jake"))
        self.assertEqual(self.request("/api/state")[1]["mode"], echo)

    def test_bad_bodies_are_refused_by_name_and_write_nothing(self):
        for body in ({"mode": "sleep"}, {"mode": "away", "by": "oc"}, {}, []):
            with self.subTest(body=body):
                self.assertEqual(self.request("/api/mode", body)[0], 400)
        self.assertFalse(self.path.exists())

    def test_it_is_a_strict_route_so_a_post_with_no_origin_is_refused(self):
        self.assertNotEqual(self.request("/api/mode", {"mode": "away"}, origin=False)[0], 200)
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
