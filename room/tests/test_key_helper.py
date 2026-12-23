"""test_key_helper.py: room/key_helper.py, the chair's apiKeyHelper. Fake credential store only; no real key is read or printed."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from room import api_keys, key_helper, spawn
from room.tests.test_api_auth import DUMMY, FakeCredentials

SESSION = "11111111-2222-3333-4444-555555555555"
ARGV = ["claude", "--chair", "engi3", "--gen", "7", "--session", SESSION]


class Helper(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "engi3" / "g7").mkdir(parents=True)
        self.keys = api_keys.KeyStore(FakeCredentials())
        for target in (mock.patch.object(key_helper.config, "CHAIRS_ROOT", self.root),
                       mock.patch.object(key_helper.api_keys, "KeyStore", return_value=self.keys)):
            target.start()
            self.addCleanup(target.stop)

    def run_helper(self, argv):
        out = io.StringIO()
        return key_helper.run(argv, out), out.getvalue()

    def receipts(self):
        path = self.root / "engi3" / "g7" / key_helper.RECEIPTS
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def test_real_serves_the_key_and_nothing_else_with_a_receipt_that_has_no_key(self):
        self.keys.set_key("claude", DUMMY)
        code, out = self.run_helper(ARGV)
        self.assertEqual((code, out), (0, DUMMY + "\n"))
        (row,) = self.receipts()
        self.assertEqual({k: row[k] for k in ("chair", "gen", "session", "served")},
                         {"chair": "engi3", "gen": "7", "session": SESSION, "served": "served claude"})
        self.assertRegex(row["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertNotIn(DUMMY, json.dumps(row))

    def test_red_prints_the_fixed_fake_never_reads_the_store_and_writes_served_red(self):
        with mock.patch.object(key_helper.api_keys, "KeyStore", side_effect=AssertionError("red must not build the store")):
            code, out = self.run_helper([*ARGV, "--red"])
        self.assertEqual((code, out), (0, key_helper.RED_VALUE + "\n"))
        self.assertEqual([r["served"] for r in self.receipts()], ["served red"])

    def test_an_absent_key_is_a_fixed_refusal_with_no_output_and_no_receipt(self):
        with self.assertRaisesRegex(key_helper.HelperError, "needs a stored key"):
            self.run_helper(ARGV)
        self.assertEqual(self.receipts(), [])

    def test_main_exits_nonzero_with_a_fixed_message_and_never_a_traceback_or_the_key(self):
        self.keys.set_key("claude", DUMMY)
        with mock.patch.object(key_helper, "receipt", side_effect=RuntimeError(DUMMY)), \
                mock.patch.object(sys, "argv", ["key_helper.py", *ARGV]), \
                mock.patch.object(sys, "stdout", io.StringIO()) as out, mock.patch.object(sys, "stderr", io.StringIO()) as err:
            self.assertEqual(key_helper.main(), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "key helper: failed\n")

    def test_the_argv_is_fixed_and_every_other_shape_is_refused_by_name(self):
        bad = ([], ["codex", *ARGV[1:]], ARGV[:-2], [*ARGV, "--extra"], [*ARGV, "--red", "--red"], [*ARGV, "--chair", "x"],
               ["claude", "--chair", "../x", "--gen", "7", "--session", SESSION],
               ["claude", "--chair", "engi3", "--gen", "0", "--session", SESSION],
               ["claude", "--chair", "engi3", "--gen", "7", "--session", "not-a-uuid"],
               ["claude", "--chair", "engi3", "--gen", "7", "--session"])
        for argv in bad:
            with self.subTest(argv=argv):
                with self.assertRaises(key_helper.HelperError):
                    key_helper.parse(argv)
        self.assertEqual(key_helper.parse(["claude", "--session", SESSION, "--gen", "none", "--chair", "engi3", "--red"]),
                         ("engi3", "none", SESSION, True))

    def test_no_generation_writes_the_receipt_in_the_chair_dir(self):
        self.run_helper(["claude", "--chair", "engi3", "--gen", "none", "--session", SESSION, "--red"])
        self.assertTrue((self.root / "engi3" / key_helper.RECEIPTS).is_file())

    def test_an_unwritable_receipt_fails_loud_before_any_output(self):
        self.keys.set_key("claude", DUMMY)
        with mock.patch("builtins.open", side_effect=OSError(DUMMY)):
            with self.assertRaisesRegex(key_helper.HelperError, "receipt could not be written"):
                self.run_helper(ARGV)

    def test_the_spawn_command_runs_from_a_foreign_cwd_and_matches_the_parser(self):
        command = spawn.api_key_helper(sys.executable, "engi3", 7, SESSION, red=True)
        self.assertTrue(command.startswith(f'"{sys.executable}" "{spawn.KEY_HELPER}" claude --chair engi3 --gen 7 --session '))
        self.assertEqual(key_helper.parse(["claude", *command.split(" claude ", 1)[1].split()]), ("engi3", "7", SESSION, True))
        with tempfile.TemporaryDirectory() as foreign:
            env = dict(os.environ, ROOM_CHAIRS_ROOT=str(self.root))
            # The product command (spawn.api_key_helper) carries no -I: -I hides tzdata from room.config's ZoneInfo import.
            done = subprocess.run([sys.executable, str(spawn.KEY_HELPER), "claude", "--chair", "engi3", "--gen", "7",
                                   "--session", SESSION, "--red"], cwd=foreign, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stderr.strip().splitlines()[-1:], [])      # first, so a failure shows the helper's last stderr line
        self.assertEqual((done.returncode, done.stdout), (0, key_helper.RED_VALUE + "\n"))
        self.assertEqual([r["served"] for r in self.receipts()], ["served red"])


class Settings(unittest.TestCase):
    def files(self, **kw):
        with tempfile.TemporaryDirectory() as d:
            out = spawn.chair_files("c1", Path(d) / "c1", {"url": "http://127.0.0.1:8787/mcp"}, {}, {"command": "w"}, "py", **kw)
            return json.loads(Path(out["settings"]).read_text(encoding="utf-8"))

    def test_chair_files_writes_the_helper_only_when_given_one(self):
        self.assertNotIn("apiKeyHelper", self.files())
        self.assertNotIn("apiKeyHelper", self.files(stream=True))
        command = spawn.api_key_helper("C:/py/python.exe", "c1", None, SESSION)
        self.assertEqual(self.files(api_helper=command)["apiKeyHelper"], command)
        self.assertEqual(self.files(api_helper=command, stream=True)["apiKeyHelper"], command)

    def test_helper_command_is_absolute_and_quoted_and_red_is_a_suffix(self):
        command = spawn.api_key_helper("C:/Program Files/py/python.exe", "c1", 4, SESSION)
        self.assertTrue(command.startswith('"C:/Program Files/py/python.exe" "'))
        self.assertTrue(Path(spawn.KEY_HELPER).is_absolute())
        self.assertTrue(command.endswith(f"claude --chair c1 --gen 4 --session {SESSION}"))
        self.assertTrue(spawn.api_key_helper("p", "c1", None, SESSION, red=True).endswith(f"--gen none --session {SESSION} --red"))


if __name__ == "__main__":
    unittest.main()
