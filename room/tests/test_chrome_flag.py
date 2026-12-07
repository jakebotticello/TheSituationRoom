"""An owner seat (OC/STEW) launches without Claude in Chrome unless it holds the Browser permission (the owner 433031, 900388):
`--no-chrome` instead of `--chrome`, on its Claude launch and nowhere else. The grant travels roomconfig.chrome_of -> adapter spec -> spawn.vendor_argv, for the pane, headless and stream
launches, spawn and resume alike.

    python -m unittest room.tests.test_chrome_flag
"""
import pathlib
import tempfile
import unittest

from room import adapter, roomconfig, spawn

FILES = {"settings": pathlib.Path("C:/x/s.json"), "mcp_config": pathlib.Path("C:/x/m.json")}
MODEL = "claude-opus-5-5"


class Config(unittest.TestCase):
    def test_an_owner_seat_launches_with_chrome_only_while_it_holds_browser(self):
        cfg = roomconfig.RoomConfig(chairs={
            "owner": roomconfig.Chair("claude", roles=("OC",)),
            "renamed": roomconfig.Chair("claude", roles=("Orchestrator",)),       # an alias spelling of OC
            "both": roomconfig.Chair("claude", roles=("ENG", "OC")),
            "owner_b": roomconfig.Chair("claude", roles=("OC",), permissions=("browser",)),
            "both_b": roomconfig.Chair("claude", roles=("ENG", "OC"), permissions=("browser",)),
            "owner_other": roomconfig.Chair("claude", roles=("OC",), permissions=("git_push",)),
            "eng": roomconfig.Chair("claude", roles=("ENG",)),
            "desk": roomconfig.Chair("claude", roles=("DESK",)),
            "plain": roomconfig.Chair("claude"),
        })
        for chair, want in (("owner", False), ("renamed", False), ("both", False), ("owner_b", True), ("both_b", True),
                            ("owner_other", False), ("eng", True), ("desk", True), ("plain", True), ("absent", True)):
            with self.subTest(chair=chair):
                self.assertIs(cfg.chrome_of(chair), want)


class Launch(unittest.TestCase):
    def spec(self, chrome_of=None, resume=None):
        seen = []
        a = adapter.ClaudeAdapter("a", launch=lambda spec: seen.append(spec) or {}, chrome_of=chrome_of)
        req = type("Req", (), dict(mode=next(iter(a.SPAWN_MODES)), chair="a", origin="http://127.0.0.1:8787",
                                   token="t", resume=resume, generation=1, window=None, terminal=False))()
        a.spawn(req)
        return seen[0]

    def test_the_adapter_carries_false_only_for_an_oc_chair_and_a_resume_agrees(self):
        for resume in (None, "5b0e0c1a-6d7c-4a52-9d4e-3f1a2b3c4d5e"):
            with self.subTest(resume=resume):
                self.assertIs(self.spec(lambda chair: False, resume)["chrome"], False)
                self.assertNotIn("chrome", self.spec(lambda chair: True, resume))
                self.assertNotIn("chrome", self.spec(None, resume))

    def test_an_owner_seat_follows_its_current_browser_grant_on_start_and_resume(self):
        chairs = {"a": roomconfig.Chair("claude", roles=("OC",), permissions=("browser",))}
        cfg = roomconfig.RoomConfig(chairs=chairs)
        for resume in (None, "5b0e0c1a-6d7c-4a52-9d4e-3f1a2b3c4d5e"):
            with self.subTest(resume=resume):
                self.assertNotIn("chrome", self.spec(cfg.chrome_of, resume))      # granted: the default --chrome
                chairs["a"] = roomconfig.Chair("claude", roles=("OC",))           # revoked: read afresh at the next launch
                self.assertIs(self.spec(cfg.chrome_of, resume)["chrome"], False)
                chairs["a"] = roomconfig.Chair("claude", roles=("OC",), permissions=("browser",))

    def test_the_daemon_wires_chrome_of_from_the_launch_row(self):
        src = (pathlib.Path(spawn.__file__).parent / "runtime.py").read_text(encoding="utf-8")
        self.assertIn("chrome_of=lambda chair: cfg_of().chrome_of(chair)", src,
                      "runtime's claude_kw_of must pass chrome_of, so every Claude adapter (pane and stream) gets it")

    def test_spawn_refuses_a_chrome_that_is_not_a_bool_by_name(self):
        for bad in (None, "no", 0, 1, []):
            with self.subTest(bad=bad), self.assertRaises(spawn.SpawnError) as cm:
                spawn.validate({"chair": "a", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, "chrome": bad,
                                "model": "claude-opus-5-5[1m]"})
            self.assertIn("chrome", cm.exception.detail)
        spawn.validate({"chair": "a", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, "chrome": False,
                        "model": "claude-opus-5-5[1m]"})

    def test_vendor_argv_has_exactly_one_chrome_flag_and_the_rest_is_unchanged(self):
        on = spawn.vendor_argv("claude", "sid", None, FILES, "a.g1", MODEL)
        off = spawn.vendor_argv("claude", "sid", None, FILES, "a.g1", MODEL, chrome=False)
        self.assertEqual((on.count("--chrome"), on.count("--no-chrome")), (1, 0))
        self.assertEqual((off.count("--chrome"), off.count("--no-chrome")), (0, 1))
        self.assertEqual([a for a in on if a != "--chrome"], [a for a in off if a != "--no-chrome"])

    def test_the_pane_headless_and_stream_launches_all_carry_it(self):
        cdir = pathlib.Path("C:/x/chairs/a")
        for headless in (True, False):
            for chrome, flag in ((True, "--chrome"), (False, "--no-chrome")):
                with self.subTest(headless=headless, chrome=chrome):
                    argv = spawn.build_argv("a", cdir, cdir / "work", FILES, "sid", False, "claude", "python", "n",
                                            model=MODEL, headless=headless, chrome=chrome)
                    self.assertEqual(argv.count(flag), 1)
                    self.assertEqual(argv.count("--no-chrome" if chrome else "--chrome"), 0)
        with tempfile.TemporaryDirectory() as d:
            for chrome in (True, False):
                spec = {"chair": "a", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, "stream": True, "generation": 1,
                        "model": "claude-sonnet-5-5", **({} if chrome else {"chrome": False})}
                argv = spawn.stream_launch(spec, claude="claude", python="py", wallaby={"command": "w"}, chairs=d)["argv"]
                with self.subTest(stream=chrome):
                    self.assertEqual((argv.count("--chrome"), argv.count("--no-chrome")), (1, 0) if chrome else (0, 1))


if __name__ == "__main__":
    unittest.main()
