"""Claude's --autocompact window for every Claude chair (oc `_928`, `_932`, `_949`, room:4858, room:4864, room:4874):
the room.toml key, validated as "<n>k" (never "auto": cxc2 room:9044, room:10084) at or above the double-fire floor and above the TCP point; a default
of 950k for any Claude chair that names none; carried to spawn IN THE SPEC by the adapter, and turned into exactly one
`--autocompact <value>` on the launch. Nothing else reaches the launch command.

    python -m unittest room.tests.test_autocompact
"""
import dataclasses
import json
import pathlib
import tempfile
import unittest

from room import adapter, config, models, roomconfig, spawn

BASE = '[chairs.a]\nvendor = "claude"\n'
PINNED = models.profile("claude", models.fallback("claude"))     # a chair naming no model runs the Claude fallback


class Parse(unittest.TestCase):
    def test_a_token_count_is_accepted(self):
        for value in ("901k", "950k", "9999k"):
            with self.subTest(value=value):
                cfg = roomconfig.parse(BASE + f'autocompact = "{value}"\n')
                self.assertEqual(cfg.chairs["a"].autocompact, value)
        self.assertIsNone(roomconfig.parse(BASE).chairs["a"].autocompact)          # unset: the room's default applies

    def test_anything_else_is_refused_at_boot(self):
        for value in ('"100"', '"0k"', '"10000k"', '"950k --dangerously-skip-permissions"', '"-1k"', "100", '""'):
            with self.subTest(value=value):
                with self.assertRaises(roomconfig.RoomConfigError) as cm:
                    roomconfig.parse(BASE + f"autocompact = {value}\n")
                self.assertIn("autocompact", str(cm.exception))

    def test_a_window_under_the_floor_is_refused_at_boot_and_the_error_names_the_double_fire(self):
        for value in ("1k", "100k", "163k"):
            with self.subTest(value=value):
                with self.assertRaises(roomconfig.RoomConfigError) as cm:
                    roomconfig.parse(BASE + f'autocompact = "{value}"\n')
                said = str(cm.exception)
                self.assertIn("164k floor", said)
                self.assertIn("twice", said)          # why it is refused, not just that it is

    def test_a_window_at_or_below_the_tcp_point_is_refused_and_the_error_names_it(self):
        """oc room:4858: at 90% used the lifecycle watch orders TCP; a window there compacts before the seat lands."""
        self.assertEqual(PINNED.tcp_at_k, 900)
        for value in ("164k", "500k", "899k", "900k"):
            with self.subTest(value=value):
                with self.assertRaises(roomconfig.RoomConfigError) as cm:
                    roomconfig.parse(BASE + f'autocompact = "{value}"\n')
                self.assertIn("TCP point (900k", str(cm.exception))

    def test_auto_is_refused_at_boot_by_name(self):
        """cxc2 room:9044, room:10084: "auto" is the vendor's window, which the room cannot hold above TCP. Refused,
        never translated to the default, so room.toml always says the window a chair gets."""
        for value in ("auto", "AUTO"):
            with self.subTest(value=value):
                with self.assertRaises(roomconfig.RoomConfigError) as cm:
                    roomconfig.parse(BASE + f'autocompact = "{value}"\n')
                said = str(cm.exception)
                self.assertIn("autocompact", said)
                self.assertIn("\"auto\"", said)       # it names why, not just the grammar
                self.assertIn("TCP", said)


class Default(unittest.TestCase):
    def test_the_default_is_95_percent_of_the_pinned_model_s_1m_window(self):
        self.assertEqual(PINNED.model, "claude-opus-5-5[1m]")                            # The owner, room:5288
        self.assertEqual((PINNED.window, config.CHAIR_AUTOCOMPACT_PCT), (1_000_000, 95))
        self.assertEqual(PINNED.default_autocompact, "950k")

    def test_the_default_passes_its_own_boot_checks(self):
        for p in models.vendor("claude").profiles.values():                               # every Claude model's own
            with self.subTest(model=p.model):
                roomconfig.check_autocompact("the default", p.default_autocompact, p)    # raises if not

    def test_a_claude_chair_takes_its_own_key_else_the_default_and_a_codex_chair_none(self):
        cfg = roomconfig.parse(BASE + '[chairs.b]\nvendor = "claude"\nautocompact = "960k"\n'
                                      '[chairs.x]\nvendor = "codex"\n')
        got = {k: cfg.autocompact_of(k) for k in ("a", "b", "x", "nobody")}
        self.assertEqual(got, {"a": "950k", "b": "960k", "x": None, "nobody": None})


class Summary(unittest.TestCase):
    def test_every_chair_field_reaches_api_state(self):
        """occ S2: summary() is built from the dataclass, so a new Chair field cannot be left out of the cockpit."""
        cfg = roomconfig.parse(BASE + 'autocompact = "950k"\nroles = ["ENG"]\n')
        row = cfg.summary()["chairs"]["a"]
        # chair_row drops `exe` while it is None (most chairs run the fleet's binary) and `team` while it is None, so a row without one omits it
        self.assertEqual(sorted(row), sorted(f.name for f in dataclasses.fields(roomconfig.Chair) if f.name not in ("exe", "team")))
        self.assertEqual(row["autocompact"], "950k")
        self.assertEqual(row["roles"], ["ENG"])       # a list, not a tuple: /api/state is JSON


class Spec(unittest.TestCase):
    """occ S1: spawn takes every per-chair fact from the spec. It reads no global config, so a test passes the
    value directly and a frozen config is never needed."""

    def spec(self, **extra):
        return {"chair": "a", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, "model": PINNED.model, **extra}

    def test_a_window_is_accepted_in_the_spec(self):
        self.assertEqual(spawn.validate(self.spec(autocompact="950k"))["autocompact"], "950k")
        self.assertIsNone(spawn.validate(self.spec()).get("autocompact"))

    def test_a_malformed_window_is_refused_by_name(self):
        for value in ("auto", "100", "", "950k --dangerously-skip-permissions", 950, True):
            with self.subTest(value=value):
                with self.assertRaises(spawn.SpawnError) as cm:
                    spawn.validate(self.spec(autocompact=value))
                self.assertIn("autocompact", cm.exception.detail)

    def test_spawn_s_grammar_is_config_s(self):
        """occ room:10300 (1): one grammar. spawn keeps a literal (it runs as a bare script), pinned here."""
        self.assertEqual(spawn.AUTOCOMPACT_RE.pattern, f"^{config.AUTOCOMPACT_GRAMMAR}$")
        self.assertEqual(roomconfig.AUTOCOMPACT.pattern, config.AUTOCOMPACT_GRAMMAR)

    def test_spawn_reads_no_room_config(self):
        self.assertNotIn("roomconfig", open(spawn.__file__, encoding="utf-8").read())

    def test_the_adapter_puts_the_config_s_window_in_the_spec(self):
        cfg = roomconfig.parse(BASE)
        seen = []
        a = adapter.ClaudeAdapter("a", launch=lambda spec: seen.append(spec) or {}, autocompact_of=cfg.autocompact_of)
        req = type("Req", (), dict(mode=next(iter(a.SPAWN_MODES)), chair="a", origin="http://127.0.0.1:8787",
                                   token="t", resume=None, generation=1, window=None, terminal=False))()
        a.spawn(req)
        self.assertEqual(seen[0]["autocompact"], "950k")

    def test_an_adapter_with_no_window_source_sends_none(self):
        seen = []
        a = adapter.ClaudeAdapter("a", launch=lambda spec: seen.append(spec) or {})
        req = type("Req", (), dict(mode=next(iter(a.SPAWN_MODES)), chair="a", origin="http://127.0.0.1:8787",
                                   token="t", resume=None, generation=1, window=None, terminal=False))()
        a.spawn(req)
        self.assertNotIn("autocompact", seen[0])


class Argv(unittest.TestCase):
    def argv(self, autocompact):
        files = {"settings": "s.json", "mcp_config": "m.json"}
        return spawn.build_argv("a", "C:/d", "C:/w", files, "sid", None, "claude", "python", "n", autocompact=autocompact,
                                model=PINNED.model)

    def test_the_window_is_one_flag_and_the_owners_setup_is_not_narrowed(self):
        argv = self.argv("950k")
        self.assertEqual(argv[argv.index("--autocompact") + 1], "950k")
        self.assertEqual(argv.count("--autocompact"), 1)
        self.assertNotIn("--disable-slash-commands", argv)                            # room:4918: his skills load
        self.assertNotIn("--setting-sources", argv)

    def test_no_window_adds_nothing(self):
        self.assertNotIn("--autocompact", self.argv(None))


class Env(unittest.TestCase):
    """P55-19: the same window also rides the chair's own settings `env` as CLAUDE_CODE_AUTO_COMPACT_WINDOW, the source Claude
    ranks above --autocompact and its own `auto` default. Plain tokens, only in that chair's file, only where a window is named."""
    NAME = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"

    def env(self, autocompact):
        with tempfile.TemporaryDirectory() as d:
            files = spawn.chair_files("a", pathlib.Path(d), {"url": "http://127.0.0.1:8787/mcp"}, {}, {"command": "w"},
                                      "python", autocompact=autocompact)
            return json.loads(files["settings"].read_text(encoding="utf-8"))["env"]

    def test_the_window_is_written_as_plain_tokens(self):
        for window, tokens in (("950k", "950000"), ("164k", "164000"), ("9999k", "9999000")):
            with self.subTest(window=window):
                self.assertEqual(self.env(window)[self.NAME], tokens)

    def test_no_window_writes_no_key(self):
        self.assertNotIn(self.NAME, self.env(None))

    def test_the_stream_launch_carries_the_flag_and_the_env_var_alike(self):
        with tempfile.TemporaryDirectory() as d:
            for window in ("950k", None):
                with self.subTest(window=window):
                    spec = {"chair": "a", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, "stream": True, "generation": 1,
                            "model": PINNED.model, **({"autocompact": window} if window else {})}
                    out = spawn.stream_launch(spec, claude="claude", python="py", wallaby={"command": "w"}, chairs=d)
                    env = json.loads(pathlib.Path(out["echo"]["files"]["settings"]).read_text(encoding="utf-8"))["env"]
                    if window:
                        self.assertEqual(out["argv"][out["argv"].index("--autocompact") + 1], window)
                        self.assertEqual(env[self.NAME], "950000")
                    else:
                        self.assertNotIn("--autocompact", out["argv"])
                        self.assertNotIn(self.NAME, env)

    def test_the_value_matches_the_flag_for_every_window_the_grammar_takes(self):
        for n in (1, 100, 164, 950, 9999):
            with self.subTest(n=n):
                self.assertEqual(self.env(f"{n}k")[self.NAME], str(n * 1000))


if __name__ == "__main__":
    unittest.main()
