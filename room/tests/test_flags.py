"""T3 per-room flags (orch 492651): room/flags.py loads a strict file, and the two files sit inside the product's secret fence.

    python -m unittest room.tests.test_flags
"""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from room import config, flags, resolve, rules
from room.tests.test_keyroot import ROLES, WS
from room.tests.test_roles import Frozen

ROOM = flags.ROOM_KEYS
BOARD = flags.SWITCHBOARD_KEYS


class Load(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = pathlib.Path(tmp.name) / flags.FILE

    def write(self, text):
        self.path.write_text(text, encoding="utf-8")

    def test_no_file_is_every_flag_off_by_default(self):
        got = flags.load(self.path, ROOM, {})
        self.assertEqual((got.values, set(got.sources.values())), ({name: False for name in ROOM}, {"default"}))

    def test_room_defaults_put_the_letters_on_and_a_stated_false_closes_one(self):
        got = flags.load(self.path, ROOM, {}, flags.ROOM_DEFAULTS)
        self.assertEqual(got.values, {"letters_in": True, "letters_out": True, "telegram_via_switchboard": False})
        self.assertEqual(set(got.sources.values()), {"default"})
        self.write('{"letters_in": false}')
        got = flags.load(self.path, ROOM, {}, flags.ROOM_DEFAULTS)
        self.assertEqual((got["letters_in"], got["letters_out"]), (False, True))
        self.assertEqual((got.sources["letters_in"], got.sources["letters_out"]), ("file", "default"))
        self.assertTrue(flags.load(self.path, ROOM, {"ROOM_LETTERS_IN": "1"}, flags.ROOM_DEFAULTS)["letters_in"])   # env 1 still beats a false file
        self.assertEqual(flags.describe("room", flags.load(self.path, ROOM, {}, flags.ROOM_DEFAULTS)),
                         "flags (room): letters_in=off(file) letters_out=on(default) telegram_via_switchboard=off(default)")

    def test_the_switchboard_flags_take_no_defaults(self):
        self.assertEqual(set(flags.load(self.path, BOARD, {}).values.values()), {False})

    def test_the_file_turns_a_flag_on_and_a_stated_false_stays_off(self):
        self.write('{"letters_in": true, "letters_out": false}')
        got = flags.load(self.path, ROOM, {})
        self.assertEqual(got.values, {"letters_in": True, "letters_out": False, "telegram_via_switchboard": False})
        self.assertEqual(got.sources, {"letters_in": "file", "letters_out": "file", "telegram_via_switchboard": "default"})

    def test_the_environment_can_only_force_a_flag_on(self):
        self.write('{"letters_in": true}')
        got = flags.load(self.path, ROOM, {"ROOM_LETTERS_IN": "0", "ROOM_LETTERS_OUT": "1", "ROOM_TELEGRAM_VIA_SWITCHBOARD": "yes"})
        self.assertEqual(got.values, {"letters_in": True, "letters_out": True, "telegram_via_switchboard": False})
        self.assertEqual((got.sources["letters_in"], got.sources["letters_out"]), ("file", "env"))
        self.write('{"letters_out": false}')
        self.assertTrue(flags.load(self.path, ROOM, {"ROOM_LETTERS_OUT": "1"})["letters_out"])      # a false file does not beat the override

    def test_a_bad_file_refuses_by_name_and_never_quotes_its_text(self):
        for text, why in (("{", "not valid JSON"), ("[]", "must be a JSON object"), ('{"letters_on": true}', "'letters_on'"),
                          ('{"letters_in": 1}', "letters_in must be true or false"), ('{"letters_in": "true"}', "letters_in must be true or false"),
                          ('{"letters_in": null}', "letters_in must be true or false")):
            self.write(text)
            with self.subTest(text=text), self.assertRaises(flags.FlagsError) as caught:
                flags.load(self.path, ROOM, {})
            self.assertIn(why, str(caught.exception))
            self.assertIn(flags.FILE, str(caught.exception))
        self.path.unlink()
        self.path.mkdir()                                              # a directory where the file should be
        with self.assertRaises(flags.FlagsError) as caught:
            flags.load(self.path, ROOM, {})
        self.assertIn("unreadable", str(caught.exception))

    def test_each_process_reads_only_its_own_names(self):
        self.write('{"letters": true}')
        with self.assertRaises(flags.FlagsError):
            flags.load(self.path, ROOM, {})                            # a switchboard name in a room's file
        self.assertTrue(flags.load(self.path, BOARD, {})["letters"])

    def test_the_boot_line_names_each_value_and_its_source(self):
        self.write('{"letters_in": true}')
        line = flags.describe("room", flags.load(self.path, ROOM, {"ROOM_LETTERS_OUT": "1"}))
        self.assertEqual(line, "flags (room): letters_in=on(file) letters_out=on(env) telegram_via_switchboard=off(default)")


class Config(unittest.TestCase):
    """config.load_flags() reads <state>/flags.json (the room's main() calls it; import never does): checked in a fresh interpreter so the live
    module is not disturbed."""
    SHOW = "print(config.LETTERS_IN, config.LETTERS_OUT, config.TELEGRAM_VIA_SWITCHBOARD)"

    def run_config(self, text, code):
        with tempfile.TemporaryDirectory() as tmp:
            if text is not None:
                (pathlib.Path(tmp) / flags.FILE).write_text(text, encoding="utf-8")
            env = {key: value for key, value in os.environ.items() if not key.startswith(("ROOM_LETTERS", "ROOM_TELEGRAM_VIA"))}
            env["ROOM_STATE"] = tmp
            return subprocess.run([sys.executable, "-c", code], cwd=pathlib.Path(__file__).resolve().parents[2], env=env,
                                  capture_output=True, text=True, timeout=60)

    def test_absent_file_all_off_a_file_turns_its_flags_on_and_a_bad_file_refuses_the_load(self):
        load = "from room import config; config.load_flags(); " + self.SHOW
        self.assertEqual(self.run_config(None, load).stdout.strip(), "True True False")
        self.assertEqual(self.run_config('{"letters_out": false}', load).stdout.strip(), "True False False")
        self.assertEqual(self.run_config('{"letters_in": true, "telegram_via_switchboard": true}', load).stdout.strip(), "True True True")
        bad = self.run_config('{"letters_nope": true}', load)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("letters_nope", bad.stderr)

    def test_importing_config_or_the_switchboard_never_reads_the_room_file(self):
        """A malformed tsar flags.json must not stop the independent switchboard from importing and building its server."""
        for code in ("from room import config; " + self.SHOW,
                     "from room import switchboard, flags; off = flags.Flags({k: False for k in flags.SWITCHBOARD_KEYS}, {}); "
                     "switchboard.Switchboard(port=0, flags=off).server_close()"):
            with self.subTest(code=code):
                result = self.run_config('{"letters_nope": true}', code)
                self.assertEqual(result.returncode, 0, result.stderr)


class Fence(Frozen):
    """The two files sit in the secret fence: no role writes either by any tool, and no non-OC role reads either. An OC holder's native
    Read may open a room's state folder (rules OC_OPEN_TOOLS), never the switchboard's secret folder."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = pathlib.Path(os.path.realpath(tmp.name)) / "owner"
        self.local = home / "AppData" / "Local"
        (self.local / "TSaR" / "switchboard_secret").mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"USERPROFILE": str(home), "HOME": str(home), "LOCALAPPDATA": str(self.local)})
        env.start()
        self.addCleanup(env.stop)
        self.rule = rules.Rules(config.RULES, roles_of=lambda c: ROLES.get(c, ()), permissions_of=lambda c: ())
        self.assertIsNotNone(self.rule.current(), self.rule.error)
        self.board = resolve.switchboard_secret_dir() / flags.FILE
        self.room = config.STATE / flags.FILE

    def verdict(self, chair, tool, **tool_input):
        return self.rule.evaluate(tool, tool_input, WS, WS, chair=chair)

    def assert_secret(self, chair, tool, **tool_input):
        v = self.verdict(chair, tool, **tool_input)
        self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"), (chair, tool, tool_input, v))

    def test_the_paths_are_inside_the_secret_roots(self):
        roots = resolve.Roots(WS)
        self.assertTrue(roots.secret(resolve.real(str(self.board))))
        self.assertTrue(roots.secret(resolve.real(str(self.room))))

    def test_no_role_writes_either_file_by_any_tool(self):
        for path in (self.board, self.room):
            fwd = str(path).replace("\\", "/")
            for chair in ROLES:
                with self.subTest(chair=chair, path=fwd):
                    self.assert_secret(chair, "Write", file_path=str(path), content="{}")
                    self.assert_secret(chair, "Edit", file_path=str(path), old_string="a", new_string="b")
                    self.assert_secret(chair, "Bash", command=f'echo {{}} > "{fwd}"')
                    self.assert_secret(chair, "Bash", command=f"cp x.json {fwd}")
                    self.assert_secret(chair, "PowerShell", command=f"Set-Content -Path '{path}' -Value '{{}}'")

    def test_no_non_oc_role_reads_either_file_and_nobody_reads_the_switchboards(self):
        for chair in ROLES:
            with self.subTest(chair=chair):
                self.assert_secret(chair, "Read", file_path=str(self.board))
                self.assert_secret(chair, "Bash", command=f"cat {str(self.board).replace(chr(92), '/')}")
                if chair != "oc":
                    self.assert_secret(chair, "Read", file_path=str(self.room))
                    self.assert_secret(chair, "Bash", command=f"cat {str(self.room).replace(chr(92), '/')}")


if __name__ == "__main__":
    unittest.main()
