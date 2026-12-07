"""A room's launch policy (<ROOM_HOME>/launch_policy.toml, [launch] lean_tools) and the Agent tool by role.

No file: every chair launches with `--disallowedTools AskUserQuestion`, whatever its role. A file with lean_tools = true: the
lean list, and Agent only for a chair holding ENG. A file with false is a policy that changes nothing. The policy travels
roomconfig.load_launch -> RoomConfig.lean_of -> adapter spec -> spawn.vendor_argv, for the pane, headless and stream launches,
spawn and resume alike, and the launch echo names what was disallowed and where that came from.

    python -m unittest room.tests.test_agent_flag
"""
import dataclasses
import pathlib
import tempfile
import unittest
from unittest import mock

from room import __main__ as daemon
from room import adapter, config, roomconfig, spawn

FILES = {"settings": pathlib.Path("C:/x/s.json"), "mcp_config": pathlib.Path("C:/x/m.json")}
MODEL = "claude-opus-5-5"
BASE = "AskUserQuestion"
LEAN = "AskUserQuestion,Artifact,Workflow,ReportFindings,ScheduleWakeup,SendFeedback"
LEAN_NO_AGENT = f"{LEAN},Agent"
ROOM_TOML = '[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\n'
CHAIRS = {
    "eng": roomconfig.Chair("claude", roles=("ENG",)),
    "renamed": roomconfig.Chair("claude", roles=("Engineer",)),            # an alias spelling of ENG
    "both": roomconfig.Chair("claude", roles=("OC", "ENG")),
    "oc": roomconfig.Chair("claude", roles=("OC",)),
    "desk": roomconfig.Chair("claude", roles=("DESK",)),
    "rev": roomconfig.Chair("claude", roles=("REV",)),
    "qca": roomconfig.Chair("claude", roles=("QCA",)),
    "val": roomconfig.Chair("claude", roles=("VAL",)),
    "plain": roomconfig.Chair("claude"),
}
KEEPS_AGENT = {"eng", "renamed", "both"}


def value(argv):
    """The one --disallowedTools value, after asserting the flag appears exactly once."""
    assert argv.count("--disallowedTools") == 1, argv
    return argv[argv.index("--disallowedTools") + 1]


def spec_of(cfg, chair, resume=None):
    """The adapter's launch spec for `chair` under `cfg`, as the daemon wires it (claude_kw_of)."""
    seen = []
    a = adapter.ClaudeAdapter(chair, launch=lambda spec: seen.append(spec) or {}, agent_of=cfg.agent_of, lean_of=cfg.lean_of)
    req = type("Req", (), dict(mode=next(iter(a.SPAWN_MODES)), chair=chair, origin="http://127.0.0.1:8787",
                               token="t", resume=resume, generation=1, window=None, terminal=False))()
    a.spawn(req)
    return seen[0]


def pane_argv(spec, headless):
    cdir = pathlib.Path("C:/x/chairs/a")
    return spawn.build_argv("a", cdir, cdir / "work", FILES, "sid", False, "claude", "python", "n", model=MODEL,
                            headless=headless, lean=spec.get("lean", False), agent=spec.get("agent", False))


def stream_launch(spec, chairs):
    s = {"chair": "a", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, "stream": True, "generation": 1,
         "model": "claude-sonnet-5-5", **{k: spec[k] for k in ("lean", "agent") if k in spec}}
    return spawn.stream_launch(s, claude="claude", python="py", wallaby={"command": "w"}, chairs=chairs)


class Loader(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / roomconfig.LAUNCH_POLICY
            if text is not None:
                path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
            return roomconfig.load_launch(path)

    def test_no_file_is_no_policy_and_a_false_is_a_policy(self):
        self.assertIsNone(self.load(None))
        self.assertIs(self.load("[launch]\nlean_tools = true\n"), True)
        self.assertIs(self.load("[launch]\nlean_tools = false\n"), False)
        self.assertIs(self.load(b"\xef\xbb\xbf[launch]\nlean_tools = true\n"), True)

    def test_a_present_file_that_will_not_do_is_refused_by_name(self):
        for text in ("[launch\nlean_tools = true", b"\xff\xfe", "", "lean_tools = true\n", "launch = 1\n",
                     "[launch]\n", "[launch]\nlean_tools = 1\n", '[launch]\nlean_tools = "true"\n',
                     "[launch]\nlean_tools = true\nagent = true\n", "[launch]\nlean_tools = true\n[other]\nx = 1\n",
                     "[launch]\ndisallow = ['AskUserQuestion']\n"):
            with self.subTest(text=text), self.assertRaises(roomconfig.RoomConfigError) as cm:
                self.load(text)
            self.assertIn(roomconfig.LAUNCH_POLICY, str(cm.exception))

    def test_a_policy_that_is_there_but_cannot_be_read_is_not_taken_for_none(self):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / roomconfig.LAUNCH_POLICY).mkdir()          # a directory where the file should be
            with self.assertRaises(roomconfig.RoomConfigError):
                roomconfig.load_launch(pathlib.Path(d) / roomconfig.LAUNCH_POLICY)


class Roles(unittest.TestCase):
    def test_only_a_chair_holding_eng_keeps_the_agent_tool(self):
        cfg = roomconfig.RoomConfig(chairs=CHAIRS)
        for chair in (*CHAIRS, "absent"):
            with self.subTest(chair=chair):
                self.assertIs(cfg.agent_of(chair), chair in KEEPS_AGENT)

    def test_the_policy_is_the_rooms_for_any_chair_and_none_without_a_file(self):
        for lean in (None, False, True):
            cfg = roomconfig.RoomConfig(chairs=CHAIRS, lean_tools=lean)
            for chair in (*CHAIRS, "absent"):
                with self.subTest(lean=lean, chair=chair):
                    self.assertIs(cfg.lean_of(chair), lean)


class Rooms(unittest.TestCase):
    """The same package, the same roles: only a room with lean_tools = true changes its argv."""

    def test_every_role_in_every_room_launches_with_the_value_its_room_and_role_give(self):
        want = {None: lambda keeps: BASE, False: lambda keeps: BASE, True: lambda keeps: LEAN if keeps else LEAN_NO_AGENT}
        with tempfile.TemporaryDirectory() as d:
            for lean in (None, False, True):
                cfg = roomconfig.RoomConfig(chairs=CHAIRS, lean_tools=lean)
                for chair in (*CHAIRS, "absent"):
                    spec = spec_of(cfg, chair)
                    expected = want[lean](chair in KEEPS_AGENT)
                    with self.subTest(lean=lean, chair=chair):
                        if lean is None:
                            self.assertNotIn("lean", spec)
                        else:
                            self.assertIs(spec["lean"], lean)
                        self.assertEqual(value(pane_argv(spec, headless=False)), expected)
                        self.assertEqual(value(pane_argv(spec, headless=True)), expected)
                        self.assertEqual(value(stream_launch(spec, d)["argv"]), expected)

    def test_a_resume_carries_the_same_policy(self):
        cfg = roomconfig.RoomConfig(chairs=CHAIRS, lean_tools=True)
        sid = "5b0e0c1a-6d7c-4a52-9d4e-3f1a2b3c4d5e"
        for chair in ("eng", "desk", "oc"):
            with self.subTest(chair=chair):
                resumed = spec_of(cfg, chair, sid)
                self.assertEqual(resumed.pop("resume"), sid)
                self.assertEqual(resumed, spec_of(cfg, chair))

    def test_a_direct_caller_gets_the_pre_policy_argv_whatever_it_says_about_agent(self):
        plain = spawn.vendor_argv("claude", "sid", None, FILES, "a.g1", MODEL)
        self.assertEqual(value(plain), BASE)
        self.assertEqual(value(spawn.vendor_argv("claude", "sid", None, FILES, "a.g1", MODEL, agent=True)), BASE)
        self.assertEqual(value(spawn.vendor_argv("claude", "sid", None, FILES, "a.g1", MODEL, lean=True)), LEAN_NO_AGENT)
        self.assertEqual(value(spawn.vendor_argv("claude", "sid", None, FILES, "a.g1", MODEL, lean=True, agent=True)), LEAN)
        self.assertIn("mcp__room__*", plain)                   # the room's tools stay allowed, and SendMessage is never named

    def test_the_lean_value_is_one_flag_and_the_rest_of_argv_is_unchanged(self):
        plain = spawn.vendor_argv("claude", "sid", None, FILES, "a.g1", MODEL)
        lean = spawn.vendor_argv("claude", "sid", None, FILES, "a.g1", MODEL, lean=True)
        self.assertEqual([a for a in plain if a != BASE], [a for a in lean if a != LEAN_NO_AGENT])

    def test_ask_user_question_is_in_every_value(self):
        for lean in (False, True):
            for agent in (False, True):
                self.assertIn("AskUserQuestion", spawn.disallowed(lean, agent).split(","))


class Echo(unittest.TestCase):
    def test_the_launch_echo_names_what_was_disallowed_and_where_it_came_from(self):
        with tempfile.TemporaryDirectory() as d:
            for lean, source in ((None, "default"), (False, "launch_policy"), (True, "launch_policy")):
                cfg = roomconfig.RoomConfig(chairs=CHAIRS, lean_tools=lean)
                for chair in ("eng", "desk"):
                    launch = stream_launch(spec_of(cfg, chair), d)
                    with self.subTest(lean=lean, chair=chair):
                        self.assertEqual(launch["echo"]["disallowed"], value(launch["argv"]))
                        self.assertEqual(launch["echo"]["tools_policy"], source)

    def test_a_false_policy_is_not_reported_as_the_default(self):
        self.assertEqual(spawn._tools_echo({"lean": False}), {"disallowed": BASE, "tools_policy": "launch_policy"})
        self.assertEqual(spawn._tools_echo({}), {"disallowed": BASE, "tools_policy": "default"})


class Spec(unittest.TestCase):
    def test_the_adapter_carries_the_policy_only_when_there_is_one_and_agent_only_when_true(self):
        for resume in (None, "5b0e0c1a-6d7c-4a52-9d4e-3f1a2b3c4d5e"):
            for lean in (None, False, True):
                cfg = roomconfig.RoomConfig(chairs=CHAIRS, lean_tools=lean)
                with self.subTest(resume=resume, lean=lean):
                    self.assertEqual(spec_of(cfg, "eng", resume).get("agent"), True)
                    self.assertNotIn("agent", spec_of(cfg, "desk", resume))
                    self.assertEqual(spec_of(cfg, "eng", resume).get("lean", "absent"), "absent" if lean is None else lean)
        bare = adapter.ClaudeAdapter("a", launch=lambda spec: {})
        self.assertIsNone(bare.lean_of("a"))
        self.assertIs(bare.agent_of("a"), False)

    def test_the_daemon_wires_both_readers_from_the_launch_row(self):
        src = (pathlib.Path(spawn.__file__).parent / "runtime.py").read_text(encoding="utf-8")
        for line in ("agent_of=lambda chair: cfg_of().agent_of(chair)", "lean_of=lambda chair: cfg_of().lean_of(chair)"):
            self.assertIn(line, src, "runtime's claude_kw_of must pass it, so every Claude adapter (pane and stream) gets it")

    def test_spawn_refuses_a_lean_or_agent_that_is_not_a_bool_by_name(self):
        base = {"chair": "a", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, "model": "claude-opus-5-5[1m]"}
        for field in ("lean", "agent"):
            for bad in (None, "yes", 0, 1, []):
                with self.subTest(field=field, bad=bad), self.assertRaises(spawn.SpawnError) as cm:
                    spawn.validate({**base, field: bad})
                self.assertIn(field, cm.exception.detail)
            spawn.validate({**base, field: True})
            spawn.validate({**base, field: False})


class Boot(unittest.TestCase):
    """The real boot composition (load_config, then load_seats), over two room homes of ONE package: a room's policy file is
    the only thing that differs, and the published snapshot every adapter reads carries it."""

    def boot(self, policy):
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d)
            toml = home / "room.toml"
            toml.write_text(ROOM_TOML, encoding="utf-8")
            if policy is not None:
                (home / roomconfig.LAUNCH_POLICY).write_bytes(policy.encode("utf-8"))
            with mock.patch.dict("os.environ", {}, clear=False) as env:
                env.pop("ROOM_BRIDGE", None)
                saved = roomconfig.current(), config.BRIDGE_ENABLED
                self.addCleanup(roomconfig.freeze, saved[0])
                self.addCleanup(setattr, config, "BRIDGE_ENABLED", saved[1])
                cfg = daemon.load_config(toml, home / roomconfig.LAUNCH_POLICY)
                cfg, _ = daemon.load_seats(cfg, home / "seats.json")
                published = roomconfig.current()
            return cfg, published

    def test_only_the_room_with_the_file_changes_and_the_published_snapshot_agrees(self):
        for policy, want in ((None, None), ("[launch]\nlean_tools = false\n", False), ("[launch]\nlean_tools = true\n", True)):
            with self.subTest(policy=policy):
                cfg, published = self.boot(policy)
                self.assertIs(cfg.lean_of("oc"), want)
                self.assertIs(published.lean_of("oc"), want)
                self.assertIs(dataclasses.replace(published, chairs=dict(published.chairs)).lean_of("oc"), want)   # a registry update keeps it

    def test_a_malformed_policy_stops_the_boot_by_name(self):
        with self.assertRaises(SystemExit) as cm:
            self.boot("[launch]\nlean_tools = 'yes'\n")
        self.assertIn("launch_policy.toml", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
