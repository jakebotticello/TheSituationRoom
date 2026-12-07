"""The mods pilot's seat flag (oc g182): a seat with `mods = true` launches with the room-receipts mod, `--plugin-dir` on its
Claude launch and nowhere else. The flag travels roomconfig -> adapter spec -> spawn.build_argv; OC sets it through the seat
tool, and the flag names no path.

    python -m unittest room.tests.test_mods_flag
"""
import json
import pathlib
import unittest

from room import adapter, mcp, roomconfig, spawn
from room.tests.test_seatreg import Base

BASE = '[chairs.a]\nvendor = "claude"\n'


class Config(unittest.TestCase):
    def test_off_unless_named(self):
        self.assertIs(roomconfig.parse(BASE).chairs["a"].mods, False)
        self.assertIs(roomconfig.parse(BASE + "mods = true\n").chairs["a"].mods, True)

    def test_the_accessor_is_false_for_a_chair_not_named(self):
        cfg = roomconfig.parse(BASE + "mods = true\n")
        self.assertEqual({k: cfg.mods_of(k) for k in ("a", "nobody")}, {"a": True, "nobody": False})

    def test_refused_by_name_when_not_a_bool_or_on_a_codex_chair(self):
        for text in (BASE + 'mods = "yes"\n', '[chairs.x]\nvendor = "codex"\nmods = true\n'):
            with self.subTest(text=text):
                with self.assertRaises(roomconfig.RoomConfigError) as cm:
                    roomconfig.parse(text)
                self.assertIn("mods", str(cm.exception))


class Launch(unittest.TestCase):
    def spawned(self, mods_of=None):
        seen = []
        a = adapter.ClaudeAdapter("a", launch=lambda spec: seen.append(spec) or {}, mods_of=mods_of)
        req = type("Req", (), dict(mode=next(iter(a.SPAWN_MODES)), chair="a", origin="http://127.0.0.1:8787",
                                   token="t", resume=None, generation=1, window=None, terminal=False))()
        a.spawn(req)
        return seen[0]

    def test_the_adapter_carries_it_only_when_on(self):
        self.assertIs(self.spawned(lambda chair: True)["mods"], True)
        self.assertNotIn("mods", self.spawned(lambda chair: False))
        self.assertNotIn("mods", self.spawned())

    def test_spawn_refuses_a_non_bool(self):
        with self.assertRaises(spawn.SpawnError) as cm:
            spawn.validate({"chair": "a", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, "mods": "yes",
                            "model": "claude-opus-5-5[1m]"})
        self.assertIn("mods", cm.exception.detail)

    def argv(self, **kw):
        cdir = pathlib.Path("C:/x/chairs/a")
        files = {"settings": cdir / "settings.json", "mcp_config": cdir / "mcp.json", "status": cdir / "status.py"}
        return spawn.build_argv("a", cdir, cdir / "work", files, "sid", False, "claude", "python", "n", model="claude-opus-5-5",
                                headless=True, **kw)

    def test_exactly_one_plugin_dir_and_only_when_set(self):
        on, off = self.argv(mods=True), self.argv()
        self.assertEqual(on.count("--plugin-dir"), 1)
        self.assertEqual(on[on.index("--plugin-dir") + 1], str(spawn.MODS_DIR))
        self.assertEqual(pathlib.Path(spawn.MODS_DIR).parts[-3:], ("room", "mods", "room-receipts"))
        self.assertNotIn("--plugin-dir", off)
        self.assertEqual([a for a in on if a != "--plugin-dir" and a != str(spawn.MODS_DIR)], off)


class SeatTool(Base):
    def test_oc_sets_it_on_another_seat_for_its_next_launch_and_it_persists(self):
        self.occ.busy["cc1"] = ["it has a current occupant"]
        self.adapters["cc1"] = before = ("adapter", "cc1")
        out = self.seats.apply("oc", "mods", {"name": "cc1", "mods": True})
        self.assertIs(roomconfig.current().chairs["cc1"].mods, True)
        self.assertIs(roomconfig.current().mods_of("cc1"), True)
        self.assertIs(self.adapters["cc1"], before)                 # nothing restarts
        self.assertEqual(self.dropped, [])
        self.assertIs(json.loads(self.path.read_text(encoding="utf-8"))["chairs"]["cc1"]["mods"], True)
        to, body, meta = self.rows[-1]
        self.assertEqual((to, meta["event"], meta["by"], meta["old"], meta["new"]), (["cc1"], "seat_mods", "oc", False, True))
        self.assertIn("next launch", body)
        self.assertEqual(out["seat"], "cc1")
        self.seats.apply("oc", "mods", {"name": "cc1", "mods": False})
        self.assertIs(roomconfig.current().chairs["cc1"].mods, False)

    def test_a_bad_ask_changes_nothing(self):
        was, disk = roomconfig.current(), self.path.read_bytes()
        for by, req, status, word in (
                ("cc1", {"name": "occ", "mods": True}, 403, "holds no OC"),
                ("oc", {"name": "oc", "mods": True}, 403, "own seat"),
                ("oc", {"name": "cxc2", "mods": True}, 400, "mods"),
                ("oc", {"name": "cc1", "mods": "yes"}, 400, "mods"),
                ("oc", {"name": "cc1"}, 400, "needs mods"),
                ("oc", {"name": "cc1", "mods": True, "roles": ["ENG"]}, 400, "does not take"),
                ("oc", {"name": "nobody", "mods": True}, 404, "not a seat")):
            with self.subTest(by=by, req=req):
                self.refused(by, "mods", req, status, word)
                self.assertIs(roomconfig.current(), was)
                self.assertEqual(self.path.read_bytes(), disk)

    def test_the_seat_tool_offers_it(self):
        tool = mcp.Room.TOOLS["seat"]["properties"]
        self.assertIn("mods", tool["op"]["enum"])
        self.assertEqual(tool["mods"], {"type": "boolean"})


if __name__ == "__main__":
    unittest.main()
