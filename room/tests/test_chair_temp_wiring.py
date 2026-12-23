"""P23-269 S2a: a chair's own temp root wired into the launch: the adapter's helper and spec keys, settings.json and its echo read-back,
Codex's echo, and the scratchpad finder's second base.

    python -m unittest room.tests.test_chair_temp_wiring
"""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import chair_tmp, codex, config, rules, spawn
from room.adapter import ClaudeAdapter, SpawnRequest

ORIGIN = "http://127.0.0.1:8787"
WALLABY = {"type": "stdio", "command": "python.exe", "args": ["librarian.py"], "env": {}}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = pathlib.Path(tmp.name).resolve()
        self.chairs = self.top / "chairs"
        self.chairs.mkdir()
        # seam_run routes TEMP under the repo's .git, which the room's own guard refuses (test_chair_tmp): off for these fixtures
        self.git_guard = mock.patch.object(chair_tmp, "_git_above", lambda path: None)
        self.git_guard.start()
        self.addCleanup(self.git_guard.stop)

    def env_for(self, chair, generation):
        return {name: str(self.chairs / chair / "work" / "tmp" / f"g{generation}" / "tmp") for name in spawn.TEMP_NAMES}


class Spec(Base):
    def test_the_adapter_names_the_chairs_own_root_in_the_spec(self):
        spec = ClaudeAdapter("c1", root=self.chairs)._spec(SpawnRequest("c1", "t", ORIGIN, generation=4))
        self.assertEqual(spec["temp_env"], self.env_for("c1", 4))
        self.assertNotIn("temp_skipped", spec)
        self.assertTrue(pathlib.Path(spec["temp_env"]["TEMP"]).is_dir())

    def test_a_root_that_cannot_be_made_is_named_and_the_spec_carries_no_redirect(self):
        self.git_guard.stop()
        (self.top / ".git").mkdir()
        spec = ClaudeAdapter("c1", root=self.chairs)._spec(SpawnRequest("c1", "t", ORIGIN, generation=4))
        self.assertNotIn("temp_env", spec)
        self.assertIn(".git", spec["temp_skipped"])

    def test_validate_takes_only_the_three_names_with_absolute_paths(self):
        base = {"chair": "c1", "room_mcp": {"url": f"{ORIGIN}/mcp"}, "model": "claude-opus-5-5"}
        spawn.validate(dict(base, temp_env=self.env_for("c1", 1)))
        spawn.validate(dict(base, temp_skipped="a .git sits above the root"))
        for bad in ({"PATH": str(self.top)}, {"TEMP": "relative\\dir"}, {"TEMP": 7}, ["TEMP"]):
            with self.subTest(temp_env=bad), self.assertRaisesRegex(spawn.SpawnError, "temp_env"):
                spawn.validate(dict(base, temp_env=bad))
        with self.assertRaisesRegex(spawn.SpawnError, "temp_skipped"):
            spawn.validate(dict(base, temp_skipped=7))


class Settings(Base):
    def files(self, temp_env):
        return spawn.chair_files("c1", self.top / "c1", {"url": f"{ORIGIN}/mcp"}, {"ROOM_CHAIR": "c1"}, WALLABY, "py", temp_env=temp_env)

    def test_settings_env_carries_the_temp_names_and_the_echo_reads_the_file_back(self):
        env = self.env_for("c1", 2)
        files = self.files(env)
        written = json.loads(files["settings"].read_text(encoding="utf-8"))["env"]
        self.assertEqual({k: written[k] for k in spawn.TEMP_NAMES}, env)
        self.assertEqual(written["ROOM_CHAIR"], "c1")
        self.assertEqual(spawn._temp_echo({"temp_env": env}, files), {"temp": {"names": ["TEMP", "TMP", "TMPDIR"], "dir": env["TEMP"]}})
        # the echo is the file's word, not the spec's: a name that is not in settings.json is not claimed
        del written["TMP"]
        settings = json.loads(files["settings"].read_text(encoding="utf-8"))
        settings["env"] = written
        files["settings"].write_text(json.dumps(settings), encoding="utf-8")
        self.assertEqual(spawn._temp_echo({"temp_env": env}, files)["temp"]["names"], ["TEMP", "TMPDIR"])

    def test_no_temp_key_means_no_env_and_no_echo_and_a_skip_is_named(self):
        files = self.files(None)
        written = json.loads(files["settings"].read_text(encoding="utf-8"))["env"]
        self.assertFalse(set(spawn.TEMP_NAMES) & set(written))
        self.assertEqual(spawn._temp_echo({}, files), {})
        self.assertEqual(spawn._temp_echo({"temp_skipped": "why"}, files), {"temp": {"skipped": "why"}})


class CodexEcho(unittest.TestCase):
    def test_the_echo_reads_the_app_servers_own_environment(self):
        chair = mock.Mock(base_env={"TEMP": "C:\\t", "TMP": "C:\\t", "PATH": "x"})
        self.assertEqual(codex._temp_echo({"env": {}}, chair), {"names": ["TEMP", "TMP"], "dir": "C:\\t"})
        self.assertEqual(codex._temp_echo({"skipped": "why"}, chair), {"skipped": "why"})
        self.assertEqual(codex._temp_echo({"env": {}}, object()), {"names": [], "dir": None})


class OwnPad(Base):
    def setUp(self):
        super().setUp()
        self.daemon = self.top / "daemon"
        self.chair = self.top / "chairroot"
        patch = mock.patch.object(rules, "SCRATCH_BASE", str(self.daemon))
        patch.start()
        self.addCleanup(patch.stop)

    def pad(self, base, parent="p1", session="s1"):
        path = base / "claude" / parent / session / "scratchpad"
        path.mkdir(parents=True)
        return path

    def test_a_pad_under_the_chairs_own_root_is_found_and_one_match_across_both_bases_is_the_rule(self):
        self.daemon.mkdir()
        self.assertIsNone(rules._own_pad("s1", str(self.chair)))                                  # neither base has one (the chair's does not exist yet)
        mine = self.pad(self.chair)
        self.assertEqual(pathlib.Path(rules._own_pad("s1", str(self.chair))), mine)
        self.assertIsNone(rules._own_pad("s1"))                                                   # without the second base it is not looked for
        self.pad(self.daemon, "p2")
        self.assertIsNone(rules._own_pad("s1", str(self.chair)))                                  # two pads, one per base: no pad
        self.assertIsNotNone(rules._own_pad("s1"))                                                # the daemon's alone is still the one

    def test_the_same_base_given_twice_is_counted_once(self):
        only = self.pad(self.daemon)
        self.assertEqual(pathlib.Path(rules._own_pad("s1", str(self.daemon))), only)

    def test_the_chairs_pad_base_needs_a_chair_and_an_int_generation(self):
        with mock.patch.object(config, "CHAIRS_ROOT", self.chairs):
            self.assertEqual(rules._chair_pad_base("c1", {"generation": 3}), self.env_for("c1", 3)["TEMP"])
            for chair, ctx in (("c1", {}), ("c1", {"generation": None}), ("c1", {"generation": "3"}), (None, {"generation": 3}),
                               ("c1", {"generation": True}), ("a/b", {"generation": 3})):
                with self.subTest(chair=chair, ctx=ctx):
                    self.assertIsNone(rules._chair_pad_base(chair, ctx))


if __name__ == "__main__":
    unittest.main()
