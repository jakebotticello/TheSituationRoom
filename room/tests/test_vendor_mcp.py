"""P49-6: room.vendor_mcp writes the canon entry `tsar` into Claude (through its CLI) and Codex (append-only), and never overwrites.

    python -m unittest room.tests.test_vendor_mcp

No real claude or codex runs and no real profile is touched: the Claude CLI is a scripted fake in place of vendor_mcp._cli, and Codex's
config.toml lives in a temp CODEX_HOME. The CLI's real texts for `get` are what P49-5 measured (Type/Command/Args); its absent-server text is
the older "No MCP server found" and Claude Code 2.1.329's 'No MCP server named "tsar"' (walk-001, P49-25), with synthetic server names.
"""
import io
import os
import pathlib
import tempfile
import tomllib
import unittest
from unittest import mock

from room import vendor_mcp as vm

PY, FWD = "C:/py/python.exe", "C:/app/canon_stdio.py"
GET_SAME = f"tsar:\n  Scope: User config\n  Type: stdio\n  Command: {PY}\n  Args: {FWD}\n  Environment:\n"
SECRET = "sk-secret-value"
GET_OTHER = f"tsar:\n  Scope: User config\n  Type: stdio\n  Command: zzcmd\n  Args: zzarg.js --token={SECRET}\n  Environment:\n    API_KEY={SECRET}\n"
GET_HTTP = f"tsar:\n  Scope: User config\n  Type: http\n  Command: {PY}\n  Args: {FWD}\n  Headers:\n    Authorization: {SECRET}\n"
GET_NONE = (1, "No MCP server found with name: tsar")
GET_NONE_2_1_329 = (1, 'No MCP server named "tsar". Configured servers: zzone, zztwo')
GET_OTHER_NAME = (1, 'No MCP server named "zzother". Configured servers: zzone, zztwo')


class FakeCli:
    """Scripted `claude mcp ...`: `get` answers come from a list, the first of which is reused when only one is given."""

    def __init__(self, gets, add=(0, "Added")):
        self.gets, self.add, self.calls = list(gets), add, []

    def __call__(self, *argv):
        self.calls.append(argv)
        if argv[:3] == ("claude", "mcp", "get"):
            return self.gets.pop(0) if len(self.gets) > 1 else self.gets[0]
        if argv[:3] == ("claude", "mcp", "add"):
            return self.add
        raise AssertionError(argv)

    def adds(self):
        return [c for c in self.calls if c[2] == "add"]


class Claude(unittest.TestCase):
    def test_an_absent_entry_is_added_through_the_cli_and_read_back(self):
        cli = FakeCli([GET_NONE, (0, GET_SAME)])
        with mock.patch.object(vm, "_cli", cli):
            self.assertEqual(vm.claude(PY, [FWD]), "written")
        self.assertEqual(cli.adds(), [("claude", "mcp", "add", "--scope", "user", "tsar", "--", PY, FWD)])

    def test_claude_2_1_329s_absent_text_is_added_and_read_back(self):
        cli = FakeCli([GET_NONE_2_1_329, (0, GET_SAME)])
        with mock.patch.object(vm, "_cli", cli):
            self.assertEqual(vm.claude(PY, [FWD]), "written")
        self.assertEqual(cli.adds(), [("claude", "mcp", "add", "--scope", "user", "tsar", "--", PY, FWD)])

    def test_another_servers_name_is_not_read_as_ours_absent(self):
        for got in (GET_OTHER_NAME, (1, 'No MCP server named "tsar-two". Configured servers: zzone'), (1, "No MCP server named tsar")):
            with self.subTest(got=got):
                cli = FakeCli([got])
                self.assertIn("cannot tell", self.refusal(cli))
                self.assertEqual(cli.adds(), [])

    def test_an_equal_entry_is_left_alone(self):
        cli = FakeCli([(0, GET_SAME)])
        with mock.patch.object(vm, "_cli", cli):
            self.assertEqual(vm.claude(PY, [FWD]), "unchanged")
        self.assertEqual(cli.adds(), [])

    def refusal(self, cli):
        with mock.patch.object(vm, "_cli", cli), self.assertRaises(vm.VendorError) as caught:
            vm.claude(PY, [FWD])
        message = str(caught.exception)
        for leaked in (SECRET, "API_KEY", "zzarg.js", "zzcmd", "Authorization"):       # no value, no raw CLI text, on any branch
            self.assertNotIn(leaked, message)
        return message

    def test_a_different_entry_names_the_differing_fields_and_adds_nothing(self):
        cli = FakeCli([(0, GET_OTHER)])
        message = self.refusal(cli)
        self.assertIn("different `tsar` entry", message)
        self.assertIn("Command, Args differ", message)
        self.assertEqual(cli.adds(), [])

    def test_an_http_entry_is_different_by_its_type_and_its_headers_stay_hidden(self):
        cli = FakeCli([(0, GET_HTTP)])
        self.assertIn("Type differ", self.refusal(cli))
        self.assertEqual(cli.adds(), [])

    def test_an_unrecognised_failure_is_not_read_as_absent_and_its_text_stays_hidden(self):
        cli = FakeCli([(7, f"Error: config is corrupt near {SECRET}")])
        message = self.refusal(cli)
        self.assertIn("cannot tell", message)
        self.assertIn("exit 7", message)
        self.assertEqual(cli.adds(), [])

    def test_a_failed_add_is_named_by_its_exit_code_only(self):
        message = self.refusal(FakeCli([GET_NONE], add=(3, f"boom {SECRET}")))
        self.assertIn("claude mcp add failed (exit 3)", message)

    def test_a_readback_that_differs_from_what_was_written_fails_loud_and_hidden(self):
        message = self.refusal(FakeCli([GET_NONE, (0, GET_OTHER)]))
        self.assertIn("readback", message)
        self.assertIn("Command, Args", message)

    def test_a_readback_of_the_wrong_type_fails_even_when_command_and_args_match(self):
        self.assertIn("differs: Type", self.refusal(FakeCli([GET_NONE, (0, GET_HTTP)])))

    def test_a_failed_readback_is_named_by_its_exit_code_and_its_text_stays_hidden(self):
        message = self.refusal(FakeCli([GET_NONE, (5, f"Error {SECRET}")]))
        self.assertIn("exit 5", message)

    def test_a_missing_claude_cli_names_the_fix(self):
        with mock.patch.object(vm.cli_path, "find", return_value=None), self.assertRaises(vm.VendorError) as caught:
            vm._cli("claude", "mcp", "get", "tsar")
        self.assertIn("not on PATH", str(caught.exception))


class Codex(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = pathlib.Path(self.dir.name) / "config.toml"
        patch = mock.patch.dict(os.environ, {"CODEX_HOME": self.dir.name})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_missing_file_is_created_with_the_table(self):
        self.assertEqual(vm.codex(PY, [FWD]), "written")
        self.assertEqual(tomllib.loads(self.path.read_text(encoding="utf-8"))["mcp_servers"]["tsar"], {"command": PY, "args": [FWD]})

    def test_the_persons_text_is_kept_byte_for_byte_and_the_table_is_separated_from_it(self):
        for old in ("model = 'x'\n[mcp_servers.other]\ncommand = 'zzcmd'\n", "model = 'x'", "model = 'x'\n\n"):
            with self.subTest(old=old):
                self.path.write_bytes(old.encode("utf-8"))
                self.assertEqual(vm.codex(PY, [FWD]), "written")
                new = self.path.read_bytes().decode("utf-8")
                self.assertTrue(new.startswith(old))
                self.assertIn("\n\n[mcp_servers.tsar]\n", new)
                servers = tomllib.loads(new).get("mcp_servers")
                self.assertEqual(servers["tsar"], {"command": PY, "args": [FWD]})

    def test_a_backslash_path_survives_the_round_trip(self):
        py = "C:\\Program Files\\Python\\python.exe"
        self.assertEqual(vm.codex(py, [FWD]), "written")
        self.assertEqual(tomllib.loads(self.path.read_text(encoding="utf-8"))["mcp_servers"]["tsar"]["command"], py)

    def test_an_equal_table_is_left_alone_with_or_without_enabled_true(self):
        for extra in ("", "enabled = true\n"):
            with self.subTest(extra=extra):
                text = f"[mcp_servers.tsar]\ncommand = '{PY}'\nargs = ['{FWD}']\n{extra}"
                self.path.write_text(text, encoding="utf-8", newline="\n")
                self.assertEqual(vm.codex(PY, [FWD]), "unchanged")
                self.assertEqual(self.path.read_text(encoding="utf-8"), text)

    def test_a_different_or_disabled_table_names_the_fields_hides_values_and_writes_nothing(self):
        cases = ((f"[mcp_servers.tsar]\ncommand = 'zzcmd'\nargs = ['zzarg.js', '--token={SECRET}']\n[mcp_servers.tsar.env]\nKEY = '{SECRET}'\n",
                  "command differs; args differs; key `env` is extra"),
                 (f"[mcp_servers.tsar]\ncommand = '{PY}'\nargs = ['{FWD}']\nenabled = false\n", "enabled is not true"),
                 (f"[mcp_servers.tsar]\ncommand = '{PY}'\nargs = ['{FWD}', '--token={SECRET}']\n", "args differs"),
                 ("[mcp_servers]\ntsar = 'x'\n", "it is not a table"))
        for text, why in cases:
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8", newline="\n")
                with self.assertRaises(vm.VendorError) as caught:
                    vm.codex(PY, [FWD])
                message = str(caught.exception)
                self.assertIn("different [mcp_servers.tsar]", message)
                self.assertIn(why, message)
                for leaked in (SECRET, "zzarg.js", "zzcmd", "env ="):
                    self.assertNotIn(leaked, message)
                self.assertEqual(self.path.read_text(encoding="utf-8"), text)

    def test_an_inline_mcp_servers_table_refuses_before_any_write(self):
        text = "mcp_servers = { other = { command = 'zzcmd' } }\n"
        self.path.write_text(text, encoding="utf-8", newline="\n")
        with self.assertRaises(vm.VendorError) as caught:
            vm.codex(PY, [FWD])
        self.assertIn("not valid TOML", str(caught.exception))
        self.assertEqual(self.path.read_text(encoding="utf-8"), text)

    def test_a_file_that_is_not_toml_refuses_and_is_untouched(self):
        self.path.write_text("[mcp_servers\n", encoding="utf-8", newline="\n")
        with self.assertRaises(vm.VendorError):
            vm.codex(PY, [FWD])
        self.assertEqual(self.path.read_text(encoding="utf-8"), "[mcp_servers\n")

    def test_the_default_home_is_the_users_dot_codex(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CODEX_HOME")
            self.assertEqual(vm.codex_path(), pathlib.Path.home() / ".codex" / "config.toml")


class Gate(unittest.TestCase):
    def test_the_flag_passes_and_a_non_terminal_without_it_refuses(self):
        vm.signed_in(True, stdin=io.StringIO(""))
        with self.assertRaises(vm.VendorError) as caught:
            vm.signed_in(False, stdin=io.StringIO(""), stdout=io.StringIO())
        self.assertIn("--signed-in", str(caught.exception))

    def test_a_terminal_needs_a_typed_yes(self):
        class Tty(io.StringIO):
            def isatty(self):
                return True
        vm.signed_in(False, stdin=Tty("YES\n"), stdout=io.StringIO())
        with self.assertRaises(vm.VendorError):
            vm.signed_in(False, stdin=Tty("no\n"), stdout=io.StringIO())

    def test_the_entry_must_point_at_real_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            fwd = pathlib.Path(tmp) / "canon_stdio.py"
            with self.assertRaises(vm.VendorError) as caught:
                vm.wanted(vm.sys.executable, str(fwd))
            self.assertIn("does not exist", str(caught.exception))
            fwd.write_text("", encoding="utf-8")
            self.assertEqual(vm.wanted(vm.sys.executable, str(fwd)), (vm.sys.executable, [str(fwd)]))
            with self.assertRaises(vm.VendorError):
                vm.wanted(str(pathlib.Path(tmp) / "nope.exe"), str(fwd))
            with self.assertRaises(vm.VendorError):
                vm.wanted(vm.sys.executable, str(fwd) + ".nope")

    def test_the_interpreter_and_forwarder_default_to_what_room_install_recorded_with_no_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = pathlib.Path(tmp) / "TSaR" / "app"
            app.mkdir(parents=True)
            (app / "canon_stdio.py").write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
                with self.assertRaises(vm.VendorError) as caught:                   # no python.txt: never sys.executable
                    vm.wanted(None, None)
                self.assertIn("python.txt", str(caught.exception))
                self.assertIn("room.install", str(caught.exception))
                (app / "python.txt").write_text(vm.sys.executable + "\n", encoding="ascii")
                self.assertEqual(vm.wanted(None, None), (vm.sys.executable, [str(app / "canon_stdio.py")]))


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fwd = str(pathlib.Path(self.tmp.name) / "canon_stdio.py")
        pathlib.Path(self.fwd).write_text("", encoding="utf-8")

    def test_no_sign_in_means_no_vendor_call(self):
        with mock.patch.object(vm, "claude") as claude, mock.patch.object(vm, "codex") as codex, self.assertRaises(vm.VendorError):
            vm.run({"claude", "codex"}, python=vm.sys.executable, forwarder=self.fwd, stdin=io.StringIO(""), stdout=io.StringIO())
        claude.assert_not_called()
        codex.assert_not_called()

    def test_one_vendors_refusal_is_reported_and_does_not_stop_the_other(self):
        with mock.patch.object(vm, "claude", side_effect=vm.VendorError("different")), mock.patch.object(vm, "codex", return_value="written"):
            got = vm.run({"claude", "codex"}, python=vm.sys.executable, forwarder=self.fwd, flag=True)
        self.assertEqual(got, {"claude": "refused: different", "codex": "written"})

    def test_only_the_named_vendor_runs(self):
        with mock.patch.object(vm, "claude") as claude, mock.patch.object(vm, "codex", return_value="unchanged"):
            self.assertEqual(vm.run({"codex"}, python=vm.sys.executable, forwarder=self.fwd, flag=True), {"codex": "unchanged"})
        claude.assert_not_called()

    def test_main_exits_one_on_any_refusal_and_zero_otherwise(self):
        base = ["--signed-in", "--python", vm.sys.executable, "--forwarder", self.fwd]
        with mock.patch.object(vm, "codex", side_effect=vm.VendorError("x")):
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(vm.main([*base, "--codex"]), 1)
        with mock.patch.object(vm, "codex", return_value="written"), mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(vm.main([*base, "--codex"]), 0)


if __name__ == "__main__":
    unittest.main()
