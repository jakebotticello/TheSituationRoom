"""The native mail mode (P18-13 S5, oc 209142/209212, REV 209117/209160): a seat's `mail` field is the DESIRED mode for its
next launch; one snapshot at spawn writes that launch's env, its settings hooks and its echo; native.hello gates on the
launch's echo, never the field; and a chair launched with hook gets its mail back from native only on proof that nothing
older can still submit.

    python -m unittest room.tests.test_native_mail
"""
import json
import pathlib
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import adapter, batches, db, mcp, native, native_ctl, roomconfig, spawn
from room.store import Store
from room.tests.test_seatreg import Base
from room.tests.test_spawn import SPEC, WALLABY, FakeShim

ARC = "T_arc"
CLAUDE = '[chairs.a]\nvendor = "claude"\n'


class Config(unittest.TestCase):
    def test_hook_unless_named_and_the_accessor_says_so_for_a_stranger(self):
        cfg = roomconfig.parse(CLAUDE + "mods = true\nmail = \"native\"\n")
        self.assertEqual(roomconfig.parse(CLAUDE).chairs["a"].mail, "hook")
        self.assertEqual({k: cfg.mail_of(k) for k in ("a", "nobody")}, {"a": "native", "nobody": "hook"})

    def test_native_needs_a_claude_chair_with_mods_and_a_bad_value_is_refused_by_name(self):
        for text, word in ((CLAUDE + 'mail = "native"\n', "mods"),
                           ('[chairs.x]\nvendor = "codex"\nmods = false\nmail = "native"\n', "mods"),
                           (CLAUDE + 'mail = "carrier-pigeon"\n', "mail must be one of"),
                           (CLAUDE + "mail = 1\n", "mail must be one of")):
            with self.subTest(text=text), self.assertRaises(roomconfig.RoomConfigError) as cm:
                roomconfig.parse(text)
            self.assertIn(word, str(cm.exception))

    def test_the_registry_row_round_trips_it(self):
        chair = roomconfig.parse(CLAUDE + "mods = true\nmail = \"native\"\n").chairs["a"]
        row = roomconfig.chair_row(chair)
        self.assertEqual(row["mail"], "native")
        self.assertEqual(roomconfig.parse_chair("a", row), chair)


class Launch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.chairs = pathlib.Path(self._tmp.name)
        self.hooks = (self.chairs / "hook_pretooluse.py", self.chairs / "hook_posttooluse.py")
        for h in self.hooks:
            h.write_text("", encoding="utf-8")

    def go(self, spec):
        echo = spawn.spawn_chair(dict(SPEC, **spec), claude=r"C:\bin\claude.exe", python=r"C:\py\python.exe", wallaby=WALLABY,
                                 chairs=self.chairs, hooks=self.hooks, launch=FakeShim(self.chairs), report_timeout=2)
        path = pathlib.Path(echo["files"]["settings"])
        return echo, path.read_bytes(), json.loads(path.read_text(encoding="utf-8"))

    def test_native_writes_the_env_and_drops_only_the_two_mail_hooks(self):
        echo, _, settings = self.go({"mods": True, "mail": "native"})
        self.assertEqual(settings["env"]["ROOM_NATIVE"], "1")
        self.assertEqual(sorted(settings["hooks"]), ["PostToolUse", "PreToolUse"])
        self.assertEqual(echo["mail"], "native")

    def test_hook_is_byte_identical_to_a_launch_that_never_heard_of_mail(self):
        echo, plain, settings = self.go({})
        _, named, _ = self.go({"mail": "hook"})
        self.assertEqual(plain, named)
        self.assertNotIn("ROOM_NATIVE", settings["env"])
        self.assertEqual(sorted(settings["hooks"]), ["PostToolUse", "PreToolUse", "Stop", "UserPromptSubmit"])
        self.assertNotIn("mail", echo)                                     # no key is the hook, as before native existed

    def test_going_back_to_hook_leaves_no_stale_native_env_or_settings(self):
        """The second launch of the same chair directory rewrites settings.json: native, then hook."""
        _, native_bytes, _ = self.go({"mods": True, "mail": "native"})
        echo, hook_bytes, settings = self.go({"mods": True})
        self.assertNotEqual(native_bytes, hook_bytes)
        self.assertNotIn("ROOM_NATIVE", settings["env"])
        self.assertIn("UserPromptSubmit", settings["hooks"])
        self.assertIn("Stop", settings["hooks"])
        self.assertNotIn("mail", echo)

    def test_one_value_drives_the_env_the_hooks_and_the_echo(self):
        for mail in ("hook", "native"):
            with self.subTest(mail=mail):
                echo, _, settings = self.go({"mods": True, "mail": mail})
                self.assertEqual(echo.get("mail", "hook"), mail)
                self.assertEqual("ROOM_NATIVE" in settings["env"], mail == "native")
                self.assertEqual("Stop" in settings["hooks"], mail == "hook")

    def test_validate_refuses_native_without_mods_and_an_unknown_mode(self):
        for extra, word in (({"mail": "native"}, "needs mods"), ({"mail": "native", "mods": False}, "needs mods"),
                            ({"mail": "smoke", "mods": True}, "mail must be one of")):
            with self.subTest(extra=extra), self.assertRaises(spawn.SpawnError) as cm:
                spawn.validate(dict(SPEC, **extra))
            self.assertIn(word, cm.exception.detail)

    def test_the_adapter_carries_native_only_when_the_seat_says_so(self):
        for mail_of, want in ((lambda chair: "native", "native"), (lambda chair: "hook", None), (None, None)):
            seen = []
            a = adapter.ClaudeAdapter("a", launch=lambda spec: seen.append(spec) or {}, mail_of=mail_of)
            req = types.SimpleNamespace(mode=next(iter(a.SPAWN_MODES)), chair="a", origin="http://127.0.0.1:8787", token="t",
                                        resume=None, generation=1, window=None, terminal=False)
            a.spawn(req)
            self.assertEqual(seen[0].get("mail"), want)


class SeatTool(Base):
    def test_oc_sets_it_for_the_next_launch_and_a_running_occupant_is_untouched(self):
        self.occ.busy["cc1"] = ["it has a current occupant"]
        self.adapters["cc1"] = before = ("adapter", "cc1")
        self.seats.apply("oc", "mods", {"name": "cc1", "mods": True})
        self.seats.apply("oc", "mail", {"name": "cc1", "mail": "native"})
        self.assertEqual(roomconfig.current().mail_of("cc1"), "native")
        self.assertIs(self.adapters["cc1"], before)
        self.assertEqual(self.dropped, [])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["chairs"]["cc1"]["mail"], "native")
        to, body, meta = self.rows[-1]
        self.assertEqual((to, meta["event"], meta["by"], meta["old"], meta["new"]), (["cc1"], "seat_mail", "oc", "hook", "native"))
        self.assertIn("next launch", body)
        self.seats.apply("oc", "mail", {"name": "cc1", "mail": "hook"})
        self.assertEqual(roomconfig.current().mail_of("cc1"), "hook")

    def test_a_bad_ask_changes_nothing(self):
        self.seats.apply("oc", "mods", {"name": "cc1", "mods": True})
        self.seats.apply("oc", "mail", {"name": "cc1", "mail": "native"})
        was, disk = roomconfig.current(), self.path.read_bytes()
        for by, op, req, status, word in (
                ("cc1", "mail", {"name": "occ", "mail": "hook"}, 403, "holds no OC"),
                ("oc", "mail", {"name": "oc", "mail": "hook"}, 403, "own seat"),
                ("oc", "mail", {"name": "cxc2", "mail": "native"}, 400, "mods"),
                ("oc", "mail", {"name": "cc1", "mail": "smoke"}, 400, "mail must be one of"),
                ("oc", "mail", {"name": "cc1"}, 400, "needs mail"),
                ("oc", "mail", {"name": "cc1", "mail": "hook", "roles": ["ENG"]}, 400, "does not take"),
                ("oc", "mail", {"name": "nobody", "mail": "hook"}, 404, "not a seat"),
                ("oc", "mods", {"name": "cc1", "mods": False}, 400, "mods")):      # mods off under a native seat
            with self.subTest(by=by, op=op, req=req):
                self.refused(by, op, req, status, word)
                self.assertIs(roomconfig.current(), was)
                self.assertEqual(self.path.read_bytes(), disk)

    def test_native_without_mods_is_refused_by_name(self):
        self.refused("oc", "mail", {"name": "cc1", "mail": "native"}, 400, "mods")

    def test_the_seat_tool_offers_it(self):
        tool = mcp.Room.TOOLS["seat"]["properties"]
        self.assertIn("mail", tool["op"]["enum"])
        self.assertEqual(tool["mail"], {"type": "string", "enum": ["hook", "native"]})


class FakeOcc:
    """Just what native.reconcile, tick and mail_view read of the occupancy."""

    def __init__(self, generation=1, echo=None):
        self.adapters = {"c1": object()}
        self.refs = {("c1", "current"): types.SimpleNamespace(generation=generation, echo=echo or {})}
        self.creds = {"c1": {generation}}
        self.flight = False
        self.chairs = types.SimpleNamespace(generations=lambda chair: set(self.creds.get(chair, ())))

    def ref(self, chair, role="current"):
        return self.refs.get((chair, role))

    def launching(self, chair):
        return self.flight

    def chair_lock(self, chair):
        return threading.RLock()

    def state(self, chair):
        return "idle"

    def quiet_s(self, chair):
        return 60.0


class Reconcile(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=mcp.Chairs(self.tmp / "t.json"))
        self.occ = self.room.occupancy = FakeOcc()               # current generation 1, launched with hook
        self.native_epoch = batches.fence(self.store, self.log, "c1", ARC, "native")
        batches.enable(self.store, self.log, "c1", ARC, "native", self.native_epoch)
        self.standing = []                                        # native attempts the room would list for c1
        patch = mock.patch.object(batches, "unresolved", side_effect=lambda store, chair: list(self.standing))
        patch.start()
        self.addCleanup(patch.stop)

    def events(self, name):
        return [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == name]

    def transport(self):
        return batches._active(self.store, "c1")

    def mail(self, body="go"):
        return db.record(self.log, self.store, frm="oc", to=["c1"], kind="order", arc=ARC, body=body)

    def test_a_hook_generation_on_a_native_chair_gets_the_hook_back_at_a_new_epoch(self):
        self.mail()
        self.assertEqual(self.transport(), ("native", 1, True))
        out = native.reconcile(self.room)
        self.assertEqual(self.transport(), ("hook", 2, True))               # fence then enable, one epoch past native's 1
        self.assertEqual([e["meta"]["event"] for e in out], ["native_restore"])
        self.assertEqual(self.events("native_restore")[0]["meta"]["transport"], "hook")

    def test_after_the_move_exactly_one_path_delivers(self):
        self.mail()
        native.reconcile(self.room)
        hook = batches.make(self.store, self.log, "c1", ARC, 1.0, 1, "S1", "wake", epoch=batches.door_epoch(self.store, "c1"))
        self.assertIsNotNone(hook)                                          # the hook doors work again
        for epoch in (1, self.transport()[1]):
            self.assertIsNone(batches.claim(self.store, self.log, "c1", ARC, 1.0, 1, "S1", "native", epoch))   # native does not

    def test_between_fence_and_enable_nobody_delivers(self):
        self.mail()
        batches.fence(self.store, self.log, "c1", ARC, "hook")
        self.assertIsNone(batches.make(self.store, self.log, "c1", ARC, 1.0, 1, "S1", "wake", epoch=None))
        self.assertIsNone(batches.claim(self.store, self.log, "c1", ARC, 1.0, 1, "S1", "native", self.native_epoch))

    def test_each_unsafe_cause_leaves_it_fenced_notes_once_and_the_next_pass_retries(self):
        stuck = [{"batch_id": "room:5", "claim_id": "room:6", "stage": "needs_resolve", "age_s": 5}]
        causes = {
            "attempt": lambda on: setattr(self, "standing", list(stuck) if on else []),
            "handoff": lambda on: self.occ.refs.__setitem__(("c1", "prev"), object()) if on else self.occ.refs.pop(("c1", "prev")),
            "flight": lambda on: setattr(self.occ, "flight", on),
            "credential": lambda on: self.occ.creds["c1"].add(0) if on else self.occ.creds["c1"].discard(0),
        }
        for name, set_cause in causes.items():
            with self.subTest(cause=name):
                self.setUp()
                set_cause(True)
                self.assertEqual(len(native.reconcile(self.room)), 1)       # the note
                self.assertEqual(self.transport()[0:3:2], ("native", False))         # fenced, still native's
                self.assertEqual(native.reconcile(self.room), [])                    # the note is once per generation
                self.assertEqual(len(self.events("native_restore_refused")), 1)
                self.assertEqual(self.events("native_restore"), [])
                set_cause(False)
                self.assertEqual([e["meta"]["event"] for e in native.reconcile(self.room)], ["native_restore"])
                self.assertEqual(self.transport()[0::2], ("hook", True))

    def test_a_generation_launched_with_native_is_left_alone(self):
        self.occ.refs[("c1", "current")] = types.SimpleNamespace(generation=1, echo={"mail": "native"})
        self.assertEqual(native.reconcile(self.room), [])
        self.assertEqual(self.transport(), ("native", self.native_epoch, True))

    def test_a_chair_the_hook_already_holds_or_with_no_occupant_is_left_alone(self):
        del self.occ.refs[("c1", "current")]
        self.assertEqual(native.reconcile(self.room), [])
        self.assertEqual(self.transport()[0], "native")
        self.setUp()
        self.room.store = Store()                                                # no record at all: the legacy hook
        self.assertEqual(native.reconcile(self.room), [])
        self.assertEqual(batches._active(self.room.store, "c1"), ("hook", 0, True))


class Tick(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=mcp.Chairs(self.tmp / "t.json"))
        self.occ = self.room.occupancy = FakeOcc(echo={"mail": "native"})
        self.gdir = self.tmp / "g1"
        (self.gdir / native_ctl.DIR).mkdir(parents=True)

    def request(self, op="status", body=None, seq=1):
        body = {"session_id": "S1", "v": 1} if body is None else body
        name = f"req-{'a' * 32}-{seq:08d}.json"
        (self.gdir / native_ctl.DIR / name).write_text(json.dumps({"nonce": "a" * 32, "seq": seq, "generation": 1, "op": op,
                                                                    "body": body}), encoding="utf-8")
        return self.gdir / native_ctl.DIR / ("resp-" + name[4:])

    def tick(self):
        return native.tick(self.room, {"c1": {"dir": str(self.gdir)}}, lambda chair: True)

    def test_a_mods_chairs_request_is_served_and_the_answer_is_the_handlers_echo(self):
        resp = self.request()
        self.assertEqual(self.tick(), {"native_ctl": None, "native_reconcile": None})
        out = json.loads(resp.read_text(encoding="utf-8"))
        self.assertEqual(out["ok"], True)
        self.assertEqual((out["result"]["transport"], out["result"]["epoch"], out["result"]["open_claim"]), ("hook", 0, None))

    def test_a_refusal_comes_back_named_and_a_chair_without_mods_is_not_served(self):
        resp = self.request(body={"session_id": "S1", "v": 1, "bogus": 1})
        self.tick()
        out = json.loads(resp.read_text(encoding="utf-8"))
        self.assertEqual(out["ok"], False)
        self.assertIn("bogus", out["error"])
        resp2 = self.request(seq=2)
        native.tick(self.room, {"c1": {"dir": str(self.gdir)}}, lambda chair: False)
        self.assertFalse(resp2.exists())

    def test_hello_over_the_files_cuts_a_native_launched_chair_over(self):
        resp = self.request("hello", {"session_id": "S1", "capable": True, "v": 1})
        self.tick()
        self.assertEqual(json.loads(resp.read_text(encoding="utf-8"))["result"], {"transport": "native", "epoch": 1, "state": "enabled"})

    def test_a_failing_control_pass_never_costs_the_reconcile_and_the_other_way_round(self):
        seen = []
        with mock.patch.object(native_ctl, "run_pass", side_effect=OSError("boom")), \
                mock.patch.object(native, "reconcile", side_effect=lambda room: seen.append("ran")):
            got = self.tick()
        self.assertEqual((got["native_ctl"], got["native_reconcile"], seen), ("OSError: boom", None, ["ran"]))
        resp = self.request()
        with mock.patch.object(native, "reconcile", side_effect=ValueError("bad")):
            got = self.tick()
        self.assertEqual((got["native_ctl"], got["native_reconcile"]), (None, "ValueError: bad"))
        self.assertTrue(resp.exists())


class View(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(tmp / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=mcp.Chairs(tmp / "t.json"))
        self.occ = self.room.occupancy = FakeOcc()

    def test_a_plain_hook_chair_is_not_listed(self):
        self.assertEqual(native.mail_view(self.room), {})

    def test_desired_beside_active_beside_the_transport_so_a_seat_change_is_not_read_as_a_switch(self):
        cfg = type(roomconfig.current())
        with mock.patch.object(cfg, "mail_of", lambda c, chair: "native"):
            self.assertEqual(native.mail_view(self.room),
                             {"c1": {"desired": "native", "active": "hook", "transport": "hook", "epoch": 0, "state": "enabled"}})
            batches.enable(self.store, self.log, "c1", ARC, "native", batches.fence(self.store, self.log, "c1", ARC, "native"))
            self.occ.refs[("c1", "current")] = types.SimpleNamespace(generation=1, echo={"mail": "native"})
            self.assertEqual(native.mail_view(self.room)["c1"],
                             {"desired": "native", "active": "native", "transport": "native", "epoch": 1, "state": "enabled"})
        self.assertEqual(native.mail_view(self.room)["c1"]["active"], "native")        # desired now hook: still listed (native)


if __name__ == "__main__":
    unittest.main()
