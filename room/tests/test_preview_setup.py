"""room.preview_setup: the pinned vendor CLI install, and the recorded-exe probe and sign-in, against a fake machine.

    python -m unittest room.tests.test_preview_setup

Nothing here reaches a network, runs a vendor program or reads the real LOCALAPPDATA: the table is a stand-in, fetch, signature and the version
runner are the module's own doors, and the TSaR folder is a temp folder whose path holds a space and an apostrophe.
"""
import hashlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import urllib.error
from types import SimpleNamespace
from unittest import mock

from room import preview_setup as setup
from room import spawn

SIGNED = ("Valid", 'CN="Anthropic, PBC", O="Anthropic, PBC", L=San Francisco, S=California, C=US')
SECRET = "sk-secret-token someone@example.com"


def tarred(files, extra=()):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for name, data in {**files, **dict(extra)}.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return out.getvalue()


def pinned(data, **over):
    return {"url": "https://example.invalid/vendor/file", "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "version": "9.9.9", **over}


class Machine(unittest.TestCase):
    """A table of two stand-in vendors, and the doors install_step takes."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.local = pathlib.Path(tmp.name).resolve() / "Jo Smith's profile" / "TSaR"
        self.local.parent.mkdir()
        self.claude_bytes = b"claude-binary"
        self.layout = ("bin/codex.exe", "bin/codex-code-mode-host.exe", "codex-path/rg.exe", "codex-resources/codex-command-runner.exe",
                       "codex-resources/codex-windows-sandbox-setup.exe")
        self.package = tarred({name: b"x" for name in self.layout})
        self.table = {
            "claude": pinned(self.claude_bytes, kind="exe", exe="claude.exe", publisher="Anthropic, PBC", url="https://example.invalid/claude.exe"),
            "codex": pinned(self.package, kind="package", exe="bin/codex.exe", layout=self.layout, url="https://example.invalid/codex.tar.gz")}
        patch = mock.patch.dict(setup.VENDOR_INSTALL, self.table, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.served = {self.table["claude"]["url"]: self.claude_bytes, self.table["codex"]["url"]: self.package}
        self.fetched, self.ran, self.progress = [], [], []
        self.signature = SIGNED
        self.version = (0, "9.9.9 (stand-in)")

    def fetch(self, pin, dest, progress):
        self.fetched.append(pin["url"])
        pathlib.Path(dest).write_bytes(self.served[pin["url"]])
        if progress:
            progress(pin["size"], pin["size"])

    def runner(self, argv, timeout=None, cwd=None):
        self.ran.append(list(argv))
        if isinstance(self.version, Exception):
            raise self.version
        return self.version

    def ctx(self):
        return SimpleNamespace(local=self.local, runner=self.runner, progress=lambda done, total: self.progress.append((done, total)))

    def install(self, provider="claude"):
        return setup.install_step(provider, self.ctx(), fetch=self.fetch, signature=lambda path: self.signature)

    def vendor_dir(self, provider="claude"):
        return self.local / "vendors" / provider

    def nothing_installed(self, provider="claude"):
        """No version folder, no marker and no staging folder is left; any older version stays as it was."""
        left = [p.name for p in self.vendor_dir(provider).glob("*")] if self.vendor_dir(provider).exists() else []
        self.assertEqual([name for name in left if name != "9.9.8"], [])
        self.assertIsNone(setup.vendor_exe(provider, self.local))


class ClaudeInstall(Machine):
    def test_a_pinned_download_is_verified_placed_proven_and_recorded(self):
        self.assertEqual(self.install(), "installed")
        exe = setup.vendor_exe("claude", self.local)
        self.assertEqual(exe, self.vendor_dir() / "9.9.9" / "claude.exe")
        self.assertEqual(exe.read_bytes(), self.claude_bytes)
        self.assertEqual(json.loads((exe.parent / setup.MARKER).read_text()), {"version": "9.9.9", "sha256": self.table["claude"]["sha256"],
                                                                               "size": len(self.claude_bytes)})
        self.assertEqual([p.name for p in self.vendor_dir().glob(".tmp-*")], [])
        self.assertEqual(self.ran[-1][1:], ["--version"])                        # the version proof ran the staged exe by its absolute path
        self.assertTrue(pathlib.Path(self.ran[-1][0]).is_absolute())
        self.assertEqual(self.progress, [(len(self.claude_bytes),) * 2])

    def test_a_second_run_changes_nothing_and_says_present(self):
        self.install()
        self.assertEqual(self.install(), "present")
        self.assertEqual(self.fetched, [self.table["claude"]["url"]])

    def test_a_download_that_is_not_the_pin_installs_nothing_and_leaves_an_older_version(self):
        (self.vendor_dir() / "9.9.8").mkdir(parents=True)
        (self.vendor_dir() / "9.9.8" / "claude.exe").write_bytes(b"older")
        for bad in (self.claude_bytes[:-1], b"x" * len(self.claude_bytes), self.claude_bytes + b"!"):
            with self.subTest(size=len(bad)):
                self.served[self.table["claude"]["url"]] = bad
                with self.assertRaises(setup.Failed):
                    self.install()
                self.nothing_installed()
        self.assertEqual((self.vendor_dir() / "9.9.8" / "claude.exe").read_bytes(), b"older")

    def test_a_signature_that_is_not_valid_from_the_publisher_installs_nothing(self):
        for signature in (("NotSigned", ""), ("HashMismatch", SIGNED[1]), ("Valid", 'CN="Someone Else"'), ("Valid", ""), ("", "")):
            with self.subTest(signature=signature):
                self.signature = signature
                with self.assertRaises(setup.Failed):
                    self.install()
                self.nothing_installed()

    def test_a_signature_check_that_did_not_run_says_so(self):
        self.signature = ("", "Get-AuthenticodeSignature : the module could not be loaded.")
        with self.assertRaises(setup.Failed) as caught:
            self.install()
        self.assertIn("signature check could not run (Get-AuthenticodeSignature : the module could not be loaded.)", str(caught.exception))
        self.nothing_installed()

    def test_a_version_proof_that_fails_installs_nothing(self):
        for version in ((0, "9.9.8"), (0, "19.9.9"), (0, "9.9.90"), (1, "9.9.9"), OSError("blocked"), subprocess.TimeoutExpired("x", 1)):
            with self.subTest(version=version):
                self.version = version
                with self.assertRaises(setup.Failed):
                    self.install()
                self.nothing_installed()

    def test_a_folder_that_is_not_this_install_is_refused_and_never_replaced(self):
        folder = self.vendor_dir() / "9.9.9"
        folder.mkdir(parents=True)
        (folder / "keep.txt").write_text("mine")
        with self.assertRaises(setup.Refusal):
            self.install()
        self.assertEqual((folder / "keep.txt").read_text(), "mine")
        self.assertEqual(self.fetched, [])

    def test_a_killed_attempts_staging_folder_is_cleared_by_the_next_run(self):
        left = self.vendor_dir() / ".tmp-9.9.9-dead"
        left.mkdir(parents=True)
        (left / "download.part").write_bytes(b"half")
        self.assertEqual(self.install(), "installed")
        self.assertFalse(left.exists())

    def test_a_pin_that_is_not_whole_is_refused_before_any_download(self):
        for field, value in (("size", None), ("size", 0), ("sha256", "abc"), ("url", "http://example.invalid/claude.exe")):
            with self.subTest(field=field, value=value):
                with mock.patch.dict(setup.VENDOR_INSTALL["claude"], {field: value}):
                    with self.assertRaises(setup.Refusal):
                        self.install()
        with self.assertRaises(setup.Refusal):
            setup.install_step("gemini", self.ctx())
        self.assertEqual(self.fetched, [])

    def test_no_vendor_text_reaches_an_answer_a_hint_or_the_return(self):
        self.version = (0, f"9.9.8 {SECRET}")
        with self.assertRaises(setup.Failed) as caught:
            self.install()
        self.assertNotIn("sk-secret", f"{caught.exception} {caught.exception.hint}")
        self.version = (0, f"9.9.9 {SECRET}")
        self.assertEqual(self.install(), "installed")


class CodexInstall(Machine):
    def test_the_whole_package_is_unpacked_and_its_layout_and_version_proved(self):
        self.assertEqual(self.install("codex"), "installed")
        folder = self.vendor_dir("codex") / "9.9.9"
        self.assertTrue(all((folder / name).is_file() for name in self.layout))
        self.assertFalse((folder / "download.part").exists())
        self.assertEqual(setup.vendor_exe("codex", self.local), folder / "bin" / "codex.exe")
        self.assertEqual(self.install("codex"), "present")

    def test_a_package_missing_a_required_file_installs_nothing(self):
        short = tarred({name: b"x" for name in self.layout[:-1]})
        self.served[self.table["codex"]["url"]] = short
        self.table["codex"].update(sha256=hashlib.sha256(short).hexdigest(), size=len(short))
        with self.assertRaises(setup.Failed):
            self.install("codex")
        self.nothing_installed("codex")

    def test_an_entry_that_would_leave_the_folder_or_a_bad_archive_installs_nothing(self):
        for data in (tarred({name: b"x" for name in self.layout}, extra={"../escape.txt": b"out"}), b"not a gzip stream"):
            with self.subTest(size=len(data)):
                self.served[self.table["codex"]["url"]] = data
                self.table["codex"].update(sha256=hashlib.sha256(data).hexdigest(), size=len(data))
                with self.assertRaises(setup.Failed):
                    self.install("codex")
                self.nothing_installed("codex")
        self.assertFalse((self.vendor_dir("codex") / "escape.txt").exists())
        self.assertFalse((self.vendor_dir("codex").parent / "escape.txt").exists())

    def test_a_package_that_unpacks_larger_than_allowed_installs_nothing(self):
        with mock.patch.object(setup, "UNPACK_MAX", 2):
            with self.assertRaises(setup.Failed):
                self.install("codex")
        self.nothing_installed("codex")


class Download(Machine):
    def pin(self, data):
        return pinned(data)

    def test_the_download_streams_into_the_file_and_reports_progress(self):
        data = b"a" * 10
        seen = []
        with mock.patch.object(setup, "CHUNK", 4):
            setup._fetch(self.pin(data), self.local.parent / "out.bin", lambda done, total: seen.append((done, total)), open_url=lambda req, timeout: io.BytesIO(data))
        self.assertEqual((self.local.parent / "out.bin").read_bytes(), data)
        self.assertEqual(seen, [(4, 10), (8, 10), (10, 10)])

    def test_a_dropped_connection_and_an_over_long_body_are_failed_not_raised(self):
        def dropped(request, timeout):
            raise urllib.error.URLError("no route")

        with self.assertRaises(setup.Failed):
            setup._fetch(self.pin(b"abc"), self.local.parent / "out.bin", None, open_url=dropped)
        with self.assertRaisesRegex(setup.Failed, "larger than the pinned size"):
            setup._fetch(self.pin(b"abc"), self.local.parent / "out.bin", None, open_url=lambda req, timeout: io.BytesIO(b"abcd"))


class RecordedExe(Machine):
    def setUp(self):
        super().setUp()
        self.runs = []

    def status(self, result):
        def run(argv, timeout=None, cwd=None):
            self.runs.append(list(argv))
            return result
        return run

    def test_with_no_recorded_cli_probe_is_missing_and_login_will_not_start(self):
        self.assertEqual(setup.probe("claude", self.status((0, "{}")), self.local), "missing_cli")
        self.assertEqual(self.runs, [])                                           # nothing on the PATH is ever asked
        with self.assertRaises(setup.Failed):
            setup.start_login("claude", lambda argv, **kw: self.runs.append(argv), self.local)
        self.assertEqual(self.runs, [])

    def test_probe_and_login_run_the_recorded_absolute_exe_and_login_carries_the_pin_env(self):
        self.install()
        exe = str(setup.vendor_exe("claude", self.local))
        self.assertEqual(setup.probe("claude", self.status((0, json.dumps({"authMethod": "claude.ai", "email": "a@b.c"}))), self.local), "signed_in")
        self.assertEqual(self.runs, [[exe, "auth", "status"]])
        calls = []
        setup.start_login("claude", lambda argv, **kw: calls.append((argv, kw)), self.local)
        (argv, kw), = calls
        self.assertEqual(argv, [exe, "auth", "login"])
        self.assertEqual((kw["env"]["DISABLE_UPDATES"], kw["env"]["DISABLE_AUTOUPDATER"]), ("1", "1"))

    def test_a_hung_status_command_is_bounded_and_failed(self):
        self.install()
        seen = []

        def hangs(argv, timeout=None, cwd=None):
            seen.append(timeout)
            raise subprocess.TimeoutExpired(argv, timeout)

        self.assertEqual(setup.probe("claude", hangs, self.local), "failed")
        self.assertEqual(seen, [setup.PROBE_TIMEOUT_S])
        self.assertLessEqual(setup.PROBE_TIMEOUT_S, 15)

    def test_the_pin_env_belongs_to_the_recorded_claude_exe_alone(self):
        self.install()
        exe = setup.vendor_exe("claude", self.local)
        self.assertEqual(setup._pinned_env(exe)["DISABLE_UPDATES"], "1")
        for other in (self.local / "vendors" / "claude" / "9.9.8" / "claude.exe", self.local / "vendors" / "codex" / "9.9.9" / "bin" / "codex.exe",
                      pathlib.Path("C:/Users/x/.local/bin/claude.exe"), "powershell.exe"):
            self.assertIsNone(setup._pinned_env(other), other)

    def test_a_marker_that_is_not_the_pin_or_a_missing_exe_records_nothing(self):
        self.install()
        folder = self.vendor_dir() / "9.9.9"
        held = (folder / setup.MARKER).read_text()
        (folder / setup.MARKER).write_text(json.dumps({"version": "9.9.9", "sha256": "0" * 64, "size": len(self.claude_bytes)}))
        self.assertIsNone(setup.vendor_exe("claude", self.local))
        (folder / setup.MARKER).write_text("not json")
        self.assertIsNone(setup.vendor_exe("claude", self.local))
        (folder / setup.MARKER).write_text(held)
        (folder / "claude.exe").unlink()
        self.assertIsNone(setup.vendor_exe("claude", self.local))

    def test_codex_probe_runs_the_recorded_exe_and_reads_only_the_exit_code_and_its_two_known_lines(self):
        self.install("codex")
        exe = str(setup.vendor_exe("codex", self.local))
        cases = [((0, "Logged in using ChatGPT"), "signed_in"),
                 ((0, "API key configured - sk-...abcd\nnotice about API keys"), "signed_in"),
                 ((0, "warning: config note\nLogged in using access token"), "signed_in"),
                 ((1, "Not logged in"), "signed_out"),
                 ((1, "warning: config note\nNot logged in\n"), "signed_out"),
                 ((0, ""), "failed"), ((0, "hello"), "failed"),                      # exit 0 without a logged-in line is never signed_in
                 ((0, "Not logged in"), "failed"), ((1, ""), "failed"),
                 ((1, "Error checking login status: boom"), "failed"),               # exit 1 is also what an error exits with
                 ((1, "Not logged in via something else"), "failed"),                # the line must be exactly the signed-out one
                 ((2, "Not logged in"), "failed"), ((101, "Logged in using ChatGPT"), "failed")]
        for result, expected in cases:
            with self.subTest(result=result):
                self.runs.clear()
                self.assertEqual(setup.probe("codex", self.status(result), self.local), expected)
                self.assertEqual(self.runs, [[exe, "login", "status"]])

    def test_codex_with_no_recorded_cli_is_missing_and_a_hung_one_is_failed_and_nothing_else_is_asked(self):
        self.assertEqual(setup.probe("codex", self.status((0, "Logged in using ChatGPT")), self.local), "missing_cli")
        self.assertEqual(self.runs, [])
        self.install("codex")
        def hangs(argv, timeout=None, cwd=None):
            raise subprocess.TimeoutExpired(argv, timeout)
        self.assertEqual(setup.probe("codex", hangs, self.local), "failed")

    def test_codex_login_opens_the_browser_flow_through_the_recorded_exe_with_no_vendor_env(self):
        with self.assertRaises(setup.Failed):
            setup.start_login("codex", lambda argv, **kw: self.runs.append(argv), self.local)      # nothing recorded: it will not start
        self.assertEqual(self.runs, [])
        self.install("codex")
        calls = []
        setup.start_login("codex", lambda argv, **kw: calls.append((argv, kw)), self.local)
        (argv, kw), = calls
        self.assertEqual((argv, kw["env"]), ([str(setup.vendor_exe("codex", self.local)), "login"], None))

    def test_a_provider_with_no_status_command_is_still_a_named_refusal(self):
        with self.assertRaises(setup.Refusal):
            setup.probe("gemini", self.status((0, "")), self.local)
        with self.assertRaises(setup.Refusal):
            setup.start_login("gemini", lambda argv, **kw: None, self.local)


class Signature(unittest.TestCase):
    """_signature hands the path to PowerShell in the environment, because `powershell -Command` rejoins its arguments with spaces."""

    @unittest.skipUnless(shutil.which("powershell.exe"), "needs Windows PowerShell")
    def test_the_real_check_reads_an_unsigned_file_in_a_plain_folder_and_in_one_with_a_space_and_an_apostrophe(self):
        """Run for real on a harmless unsigned file. The plain folder is the control: if it fails too, the check itself is not running. A path cut at the
        space or ended at the apostrophe is an error text or empty, never a status. On failure the subject is PowerShell's first line, shown here."""
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("plain", "Jo Smith's profile"):
                with self.subTest(folder=name):
                    folder = pathlib.Path(tmp) / name
                    folder.mkdir()
                    unsigned = folder / "plain.exe"
                    unsigned.write_bytes(b"not a signed program")
                    status, subject = setup._signature(unsigned)
                    self.assertIn(status, ("NotSigned", "UnknownError", "NotSupportedFileFormat"), f"the check did not run: {subject!r}")
                    self.assertEqual(subject, "")

    def test_a_check_that_did_not_run_is_named_and_not_taken_for_a_bad_signature(self):
        def fake(argv, timeout=None, cwd=None, env=None):
            return 1, "Get-AuthenticodeSignature : the module could not be loaded.\nAt line:1 char:6"

        with mock.patch.object(setup, "run_command", fake):
            self.assertEqual(setup._signature("x.exe"), ("", "Get-AuthenticodeSignature : the module could not be loaded."))
        with mock.patch.object(setup, "run_command", lambda argv, **kw: (0, "")):
            self.assertEqual(setup._signature("x.exe"), ("", ""))

    def test_the_child_always_gets_the_system_module_folder_and_this_process_keeps_its_own(self):
        seen = []

        def fake(argv, timeout=None, cwd=None, env=None):
            seen.append(env)
            return 0, "NotSigned"

        with mock.patch.object(setup, "run_command", fake):
            for inherited in ("", "C:/Program Files/PowerShell/Modules;D:/other"):
                with mock.patch.dict("os.environ", {"PSModulePath": inherited}):
                    setup._signature("x.exe")
                    self.assertEqual(os.environ["PSModulePath"], inherited)
        for env in seen:
            self.assertTrue(env["PSMODULEPATH"].lower().endswith("windowspowershell\\v1.0\\modules"), env["PSMODULEPATH"])
            self.assertNotIn(";", env["PSMODULEPATH"])

    def test_the_path_is_in_the_environment_and_not_on_the_command_line(self):
        seen = {}

        def fake(argv, timeout=None, cwd=None, env=None):
            seen.update(argv=list(argv), env=env)
            return 0, "Valid\nCN=\"Anthropic, PBC\""

        path = pathlib.Path("C:/Users/user Smith's profile/TSaR/vendors/claude/x/claude.exe")
        with mock.patch.object(setup, "run_command", fake):
            self.assertEqual(setup._signature(path), ("Valid", 'CN="Anthropic, PBC"'))
        self.assertEqual(seen["env"][setup.SIGNED_PATH_VAR], str(path))
        self.assertFalse([part for part in seen["argv"] if "Smith" in part])
        self.assertIn(f"$env:{setup.SIGNED_PATH_VAR}", seen["argv"][-1])


class ChairLaunch(Machine):
    """The update pin reaches the vendor process itself: through the chair's own generated settings `env`, on both launch paths."""
    CHAIR = {"chair": "c1", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, "model": "claude-sonnet-5-5", "generation": 1}
    PIN = {"DISABLE_UPDATES": "1", "DISABLE_AUTOUPDATER": "1"}

    def recorded(self):
        return str(self.local / "vendors" / "claude" / "9.9.9" / "claude.exe")

    def stream_env(self, claude):
        with tempfile.TemporaryDirectory() as d:
            spawn.stream_launch(dict(self.CHAIR, stream=True), claude=claude, python="py", wallaby={"command": "w"}, chairs=d)
            return json.loads((pathlib.Path(d) / "c1" / "g1" / "settings.json").read_text())["env"]

    def pane_env(self, claude, hook_env=None):
        with tempfile.TemporaryDirectory() as d:
            files = spawn.chair_files("c1", pathlib.Path(d) / "pane", self.CHAIR["room_mcp"], spawn._hook_env(dict(self.CHAIR, hook_env=hook_env or {}), claude),
                                      {"command": "w"}, "py")
            return json.loads(files["settings"].read_text())["env"]

    def test_the_recorded_exe_gets_both_flags_in_the_stream_chairs_settings_env(self):
        env = self.stream_env(self.recorded())
        self.assertEqual({key: env.get(key) for key in self.PIN}, self.PIN)

    def test_the_recorded_exe_gets_both_flags_in_the_pane_chairs_settings_env_beside_its_own(self):
        env = self.pane_env(self.recorded(), {"ROOM_CHAIR_TOKEN": "t"})
        self.assertEqual({key: env.get(key) for key in (*self.PIN, "ROOM_CHAIR_TOKEN")}, {**self.PIN, "ROOM_CHAIR_TOKEN": "t"})

    def test_any_other_claude_leaves_the_chairs_env_as_it_was(self):
        for claude in ("claude", "C:/Users/x/.local/bin/claude.exe", str(self.local / "vendors" / "claude" / "9.9.8" / "claude.exe")):
            with self.subTest(claude=claude):
                for env in (self.stream_env(claude), self.pane_env(claude)):
                    self.assertFalse(set(self.PIN) & set(env))
        spec = dict(self.CHAIR, hook_env={"A": "b"})
        self.assertEqual(spawn._hook_env(spec, "claude"), {"A": "b"})
        self.assertEqual(spawn._hook_env(spec, self.recorded()), {"A": "b", **self.PIN})
        self.assertEqual(spec["hook_env"], {"A": "b"})                             # the spec is not written to


if __name__ == "__main__":
    unittest.main()
