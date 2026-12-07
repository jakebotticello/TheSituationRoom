"""distro.preview.bootstrap: the preview setup's probe-then-act stages, against a fake machine.

    python -m unittest room.tests.test_preview_bootstrap

No process runs, no port is opened and no real LOCALAPPDATA is read: the runner, the listener probe, the clock and the sleep are the Ctx's own doors,
and the fake answers them from a dict of what the "machine" holds. The vendor CLI's status body is a PLACEHOLDER shape ([UNMEASURED]; see
bootstrap.VENDOR_CLI), so these tests pin the classification rule, not a measured vendor output.
"""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from distro.preview import bootstrap
from room import preview_setup

SHA = "a" * 40
OTHER = "b" * 40
SIGNED = (0, json.dumps({"authMethod": "claude.ai"}))          # `claude auth status` as the CLI reference documents it: JSON, exit 0 when logged in
SIGNED_OUT = (1, json.dumps({"authMethod": "none"}))           # and exit 1 when not (read from the docs, not measured on a machine)


class Machine:
    """What the fake machine holds, and the four doors a Ctx takes."""

    def __init__(self, base, status=SIGNED):
        self.base, self.ref, self.ports, self.status, self.calls, self.now = base, None, set(), status, [], 0.0
        self.local = base / "local" / "TSaR"
        self.install_code = 0
        self.installed = []
        self.python = base / "python.exe"
        self.python.write_text("", encoding="utf-8")

    def machine_file(self, name, doc):
        path = self.local / "machine" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc), encoding="utf-8")

    def runner(self, argv, timeout=None, cwd=None):
        self.calls.append(list(argv))
        tail = argv[1:]
        if argv[0] == "git":
            return 0, SHA
        if argv[0] == "where.exe":
            return (0 if argv[1] == "git" else 1), argv[1]               # git is on the PATH of the fake machine; nothing else is
        if tail[:2] == ["-m", "room.install"] and "--status" in tail:
            return 0, json.dumps({"current": {"ref": self.ref, "error": None}, "installed": []})
        if tail[:2] == ["-m", "room.install"]:
            if self.install_code:
                return self.install_code, "boom"
            self.ref = SHA
            self.ports.add(bootstrap.HOST_PORT)
            trigger = json.loads((self.local / "machine" / "bundled_room.json").read_text(encoding="utf-8"))
            self.machine_file("bundled_room.json", {**trigger, "state": "seeded"})
            return 0, json.dumps({"action": "installed", "sha": SHA})
        if tail[:2] == ["-m", "room.init"]:
            product = tail[tail.index("--product-root") + 1]
            first, preference = tail[tail.index("--first") + 1], tail[tail.index("--provider") + 1]
            self.machine_file("config.json", {"product_root": product})
            self.machine_file("bundled_room.json", {"version": 1, "state": "pending", "create_id": None, "reason": None, "roster": [],
                                                    "preference": preference, "first": first})
            return 0, json.dumps({"action": "seeded"})
        if tail[:2] == ["-m", "room.vendor_mcp"]:
            vendor = tail[2].lstrip("-")
            return 0, json.dumps({vendor: "unchanged"})
        if argv[1:3] == ["auth", "status"] and argv[0] == str(self.exe("claude")):
            return self.status
        raise AssertionError(f"unexpected command {argv}")

    def exe(self, provider):
        pin = preview_setup.VENDOR_INSTALL[provider]
        return self.local / "vendors" / provider / pin["version"] / pin["exe"]

    def install_cli(self, provider, ctx=None):
        """The install door: records the call and leaves what the real install_step leaves for the table's pin (the exe and the marker)."""
        self.installed.append(provider)
        pin = preview_setup.VENDOR_INSTALL[provider]
        folder = self.local / "vendors" / provider / pin["version"]
        self.exe(provider).parent.mkdir(parents=True, exist_ok=True)
        self.exe(provider).write_bytes(b"")
        (folder / preview_setup.MARKER).write_text(json.dumps({key: pin[key] for key in ("version", "sha256", "size")}), encoding="utf-8")
        return "installed"

    def popen(self, argv, **kw):
        self.calls.append(list(argv))

    def ctx(self, **kw):
        base = dict(product_root=str(self.base / "clone"), python=str(self.python), runtime_cache=str(self.base / "cache"), universal=str(self.base / "u"),
                    universal_docs=("A.md", "B.md"), local=self.local, runner=self.runner, popen=self.popen, install=self.install_cli,
                    listening=lambda port: port in self.ports,
                    clock=lambda: self.now, sleep=self.sleep, auth_wait_s=10.0, host_wait_s=4.0, poll_s=2.0)
        return bootstrap.Ctx(**{**base, **kw})

    def sleep(self, seconds):
        self.now += seconds

    def stage_results(self, report):
        return {name: row["result"] for name, row in report.rows.items()}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.machine = Machine(pathlib.Path(tmp.name).resolve())

    def state(self, ctx):
        return json.loads(bootstrap.state_path(ctx).read_text(encoding="utf-8"))


class FreshRun(Base):
    def test_the_default_run_stops_at_host_with_exit_zero_and_never_touches_the_vendor_cli(self):
        self.machine.status = SIGNED_OUT                                              # a friend with nothing signed in still gets Setup to exit 0
        ctx = self.machine.ctx()
        report = bootstrap.run(ctx)
        self.assertEqual(report.code, 0)
        self.assertEqual(list(report.rows), ["check", "deps", "seed", "install", "host"])
        self.assertEqual(self.machine.stage_results(report), {"check": "skipped", "deps": "skipped", "seed": "done", "install": "done", "host": "skipped"})
        self.assertFalse([c for c in self.machine.calls if c[1:2] == ["auth"]])
        self.assertEqual(self.machine.installed, [])                                  # the vendor CLI is the app's to install, never the default run's
        row = self.state(ctx)["stages"]["install"]
        self.assertEqual(set(row), {"result", "hint", "detail", "seconds"})

    def test_with_auth_the_run_continues_into_auth_and_connect_for_the_first_provider(self):
        report = bootstrap.run(self.machine.ctx(), auth=True)
        self.assertEqual(report.code, 0)
        self.assertEqual(list(report.rows), ["check", "deps", "seed", "install", "host", "cli:claude", "auth:claude", "connect:claude"])
        self.assertEqual((report.rows["cli:claude"]["result"], report.rows["auth:claude"]["result"], report.rows["connect:claude"]["result"]),
                         ("done", "skipped", "done"))
        self.assertEqual(self.machine.installed, ["claude"])

    def test_naming_an_auth_stage_runs_it_alone_without_the_flag(self):
        bootstrap.run(self.machine.ctx())
        report = bootstrap.run(self.machine.ctx(), only="auth")
        self.assertEqual(list(report.rows), ["auth:claude"])
        self.assertEqual(self.machine.installed, [])

    def test_the_seed_asks_for_the_preview_with_the_chosen_provider_and_the_install_for_the_explicit_cache(self):
        ctx = self.machine.ctx()
        bootstrap.run(ctx)
        init = next(c for c in self.machine.calls if c[1:3] == ["-m", "room.init"])
        self.assertEqual(init[init.index("--preview"):], ["--preview", "--provider", "claude", "--first", "claude"])
        install = next(c for c in self.machine.calls if c[1:3] == ["-m", "room.install"] and "--status" not in c)
        self.assertEqual(install[3:], ["main", "--runtime-cache", str(self.machine.base / "cache"), "--start-host"])

    def test_a_second_run_changes_nothing(self):
        bootstrap.run(self.machine.ctx())
        before = len([c for c in self.machine.calls if "--runtime-cache" in c or "room.init" in c])
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual(self.machine.stage_results(report)["seed"], "skipped")
        self.assertEqual(self.machine.stage_results(report)["install"], "skipped")
        self.assertEqual(len([c for c in self.machine.calls if "--runtime-cache" in c or "room.init" in c]), before)


class Conflicts(Base):
    def test_a_held_port_with_no_install_is_a_named_refusal_and_nothing_runs(self):
        self.machine.ports.add(bootstrap.HOST_PORT)
        ctx = self.machine.ctx()
        report = bootstrap.run(ctx)
        self.assertEqual((report.code, list(report.rows)), (1, ["check"]))
        self.assertIn("held", report.rows["check"]["detail"])
        self.assertFalse([c for c in self.machine.calls if c[1:3] == ["-m", "room.init"]])
        self.assertEqual(self.state(ctx)["stages"]["check"]["result"], "refused")

    def test_a_different_installed_version_is_refused_and_not_replaced(self):
        self.machine.ref = OTHER
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual(report.code, 1)
        self.assertIn("already installed", report.rows["check"]["detail"])
        self.assertFalse([c for c in self.machine.calls if "--runtime-cache" in c])

    def test_a_machine_seeded_for_something_else_or_partly_seeded_is_refused(self):
        self.machine.machine_file("config.json", {"product_root": str(self.machine.base / "elsewhere")})
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual((report.code, "partly" in report.rows["seed"]["detail"]), (1, True))
        self.machine.machine_file("bundled_room.json", {"version": 1, "state": "pending", "create_id": None, "reason": None, "roster": [],
                                                        "preference": "claude", "first": "claude"})
        report = bootstrap.run(self.machine.ctx())
        self.assertIn("seeded for something else", report.rows["seed"]["detail"])
        self.assertFalse([c for c in self.machine.calls if c[1:3] == ["-m", "room.init"]])

    def test_a_different_provider_choice_than_the_seed_holds_is_a_refusal_not_a_rewrite(self):
        bootstrap.run(self.machine.ctx())
        report = bootstrap.run(self.machine.ctx(providers=("claude", "codex"), oc_vendor="codex"))
        self.assertEqual(report.code, 1)
        self.assertIn("seeded for something else", report.rows["seed"]["detail"])

    def test_the_state_file_is_a_report_never_an_input(self):
        ctx = self.machine.ctx()
        bootstrap.state_path(ctx).parent.mkdir(parents=True)
        bootstrap.state_path(ctx).write_text(json.dumps({"stages": {"seed": {"result": "done"}, "install": {"result": "done"}}}), encoding="utf-8")
        report = bootstrap.run(ctx)
        self.assertEqual(self.machine.stage_results(report)["seed"], "done")          # the file claimed done; the machine had nothing

    def test_a_missing_tool_is_a_named_refusal_from_the_deps_probe(self):
        report = bootstrap.run(self.machine.ctx(python=str(self.machine.base / "nope.exe")))
        self.assertEqual(report.code, 1)
        self.assertIn("nope.exe", report.rows["deps"]["detail"])


class Failures(Base):
    def test_a_failed_install_is_exit_two_with_a_hint_and_stops_the_run(self):
        self.machine.install_code = 1
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual(report.code, 2)
        self.assertEqual(list(report.rows)[-1], "install")
        self.assertIn("previous version is untouched", report.rows["install"]["hint"])

    def test_a_host_that_never_comes_up_fails_after_its_bound(self):
        self.machine.ports.clear()
        real = self.machine.runner

        def no_listener(argv, timeout=None, cwd=None):
            out = real(argv, timeout, cwd)
            self.machine.ports.clear()
            return out

        report = bootstrap.run(self.machine.ctx(runner=no_listener))
        self.assertEqual((report.code, report.rows["host"]["result"]), (2, "failed"))
        self.assertGreaterEqual(self.machine.now, 4.0)


class SignIn(Base):
    def test_a_sign_in_that_times_out_leaves_the_install_done_and_waits_for_the_person(self):
        self.machine.status = SIGNED_OUT
        ctx = self.machine.ctx()
        report = bootstrap.run(ctx, auth=True)
        self.assertEqual(report.code, 3)
        self.assertEqual(self.machine.stage_results(report)["install"], "done")
        self.assertEqual(report.rows["auth:claude"]["result"], "waiting")
        self.assertIn("run it again", report.rows["auth:claude"]["hint"])
        self.assertNotIn("connect:claude", report.rows)

    def test_every_run_opens_a_fresh_sign_in_attempt(self):
        self.machine.status = SIGNED_OUT
        bootstrap.run(self.machine.ctx(), auth=True)
        bootstrap.run(self.machine.ctx(), auth=True)
        self.assertEqual(len([c for c in self.machine.calls if c == [str(self.machine.exe("claude")), "auth", "login"]]), 2)

    def test_the_sign_in_completing_during_the_wait_passes_and_connect_follows(self):
        self.machine.status = SIGNED_OUT
        def completes(argv, **kw):
            self.machine.status = SIGNED

        report = bootstrap.run(self.machine.ctx(popen=completes), auth=True)
        self.assertEqual((report.code, report.rows["auth:claude"]["result"], report.rows["connect:claude"]["result"]), (0, "done", "done"))

    def test_probe_is_signed_in_only_on_exit_zero_with_a_documented_authenticated_method(self):
        method = lambda name: json.dumps({"authMethod": name})
        cases = [(SIGNED, "signed_in"), (SIGNED_OUT, "signed_out"),
                 *[((0, method(name)), "signed_in") for name in ("claude.ai", "oauth_token", "api_key", "api_key_helper", "third_party")],
                 ((0, method("none")), "signed_out"), ((1, method("claude.ai")), "signed_out"), ((1, "not json"), "signed_out"),   # exit 1 is signed out, whatever the body
                 ((0, method("mystery")), "failed"), ((0, method(None)), "failed"), ((0, "{}"), "failed"), ((0, "[]"), "failed"), ((0, "not json"), "failed"),
                 ((0, json.dumps({"loggedIn": True})), "failed"),                                                                   # a field this CLI does not document never passes
                 ((2, method("claude.ai")), "failed"), ((-1, method("claude.ai")), "failed")]                                       # another exit code is never signed in
        self.machine.install_cli("claude")
        for status, want in cases:
            with self.subTest(status=status):
                self.machine.status = status
                self.assertEqual(bootstrap.probe("claude", self.machine.runner, self.machine.local), want)

    def test_a_cli_that_is_absent_is_missing_and_one_that_will_not_run_is_failed(self):
        def absent(argv, timeout=None, cwd=None):
            raise FileNotFoundError("no claude")

        def broken(argv, timeout=None, cwd=None):
            raise OSError("access denied")

        self.assertEqual(bootstrap.probe("claude", absent, self.machine.local), "missing_cli")           # no recorded CLI: the runner is never asked
        self.machine.install_cli("claude")
        self.assertEqual(bootstrap.probe("claude", absent, self.machine.local), "missing_cli")
        self.assertEqual(bootstrap.probe("claude", broken, self.machine.local), "failed")

    def test_the_probe_never_returns_the_cli_text(self):
        self.machine.install_cli("claude")
        self.machine.status = (0, json.dumps({"authMethod": "claude.ai", "email": "someone@example.com", "token": "sk-secret"}))
        self.assertEqual(bootstrap.probe("claude", self.machine.runner, self.machine.local), "signed_in")        # a bare state word, none of the body

    def test_a_cli_missing_at_the_auth_stage_is_a_failed_step_with_an_install_hint(self):
        def absent(argv, timeout=None, cwd=None):
            if argv[1:3] == ["auth", "status"]:
                raise FileNotFoundError("no claude")
            return self.machine.runner(argv, timeout, cwd)

        report = bootstrap.run(self.machine.ctx(runner=absent), auth=True)
        self.assertEqual((report.code, report.rows["auth:claude"]["result"]), (2, "failed"))
        self.assertIn("not installed", report.rows["auth:claude"]["detail"])

    def test_start_login_returns_at_once_and_a_cli_that_will_not_start_is_failed(self):
        calls = []

        def broken(argv, **kw):
            raise FileNotFoundError("no claude")

        with self.assertRaises(bootstrap.Failed):                                       # no recorded CLI: nothing is started, and nothing on the PATH
            bootstrap.start_login("claude", lambda argv, **kw: calls.append(argv), self.machine.local)
        self.assertEqual(calls, [])
        self.machine.install_cli("claude")
        bootstrap.start_login("claude", lambda argv, **kw: calls.append(argv), self.machine.local)
        self.assertEqual(calls, [[str(self.machine.exe("claude")), "auth", "login"]])
        with self.assertRaises(bootstrap.Failed):
            bootstrap.start_login("claude", broken, self.machine.local)
        with self.assertRaises(bootstrap.Refusal):
            bootstrap.start_login("codex", broken, self.machine.local)

    def test_a_failed_cli_install_is_exit_two_with_its_hint_and_stops_before_sign_in(self):
        def fails(provider, ctx=None):
            raise bootstrap.Failed("the download did not finish (URLError)", "check the connection, then run setup again")

        report = bootstrap.run(self.machine.ctx(install=fails), auth=True)
        self.assertEqual((report.code, list(report.rows)[-1]), (2, "cli:claude"))
        self.assertIn("check the connection", report.rows["cli:claude"]["hint"])

    def test_read_seed_returns_the_preview_keys_and_none_without_a_file(self):
        self.assertIsNone(bootstrap.read_seed(self.machine.local))
        self.machine.machine_file("bundled_room.json", {"version": 1, "state": "seeded", "create_id": "ab" * 16, "reason": None, "roster": [],
                                                        "preference": "both", "first": "codex", "auto_start": True})
        self.assertEqual(bootstrap.read_seed(self.machine.local), {"state": "seeded", "create_id": "ab" * 16, "preference": "both", "first": "codex", "auto_start": True})
        self.machine.machine_file("bundled_room.json", {"version": 1, "state": "pending", "create_id": None, "reason": None})
        self.assertEqual(bootstrap.read_seed(self.machine.local), {"state": "pending", "create_id": None, "preference": None, "first": None, "auto_start": None})

    def test_connect_never_runs_before_a_signed_in_status(self):
        self.machine.status = SIGNED_OUT
        with self.assertRaises(bootstrap.Waiting):
            bootstrap.connect_act(self.machine.ctx(), "claude")
        self.assertFalse([c for c in self.machine.calls if "room.vendor_mcp" in c])

    def test_a_refused_vendor_entry_is_a_named_refusal(self):
        real = self.machine.runner

        def refuses(argv, timeout=None, cwd=None):
            return (0, json.dumps({"claude": "refused: a different entry"})) if "room.vendor_mcp" in argv else real(argv, timeout, cwd)

        report = bootstrap.run(self.machine.ctx(runner=refuses), auth=True)
        self.assertEqual((report.code, report.rows["connect:claude"]["result"]), (1, "refused"))


class Providers(Base):
    def test_both_runs_auth_and_connect_for_the_first_provider_only(self):
        report = bootstrap.run(self.machine.ctx(providers=("claude", "codex")), auth=True)
        self.assertEqual([n for n in report.rows if ":" in n], ["cli:claude", "auth:claude", "connect:claude"])

    def test_a_codex_first_run_refuses_by_name_until_its_status_command_is_measured(self):
        report = bootstrap.run(self.machine.ctx(providers=("codex",)), auth=True)
        self.assertEqual(report.code, 1)
        self.assertIn("not measured", report.rows["auth:codex"]["detail"])
        init = next(c for c in self.machine.calls if c[1:3] == ["-m", "room.init"])
        self.assertEqual(init[init.index("--provider"):], ["--provider", "codex", "--first", "codex"])

    def test_the_preference_is_the_selection_and_a_first_outside_it_is_refused(self):
        self.assertEqual([self.machine.ctx(providers=p).preference for p in (("claude",), ("codex",), ("codex", "claude"))], ["claude", "codex", "both"])
        for kw in ({"providers": ("claude",), "oc_vendor": "codex"}, {"providers": ()}, {"providers": ("gemini",)}, {"providers": ("claude", "claude")}):
            with self.subTest(kw=kw), self.assertRaises(bootstrap.Refusal):
                self.machine.ctx(**kw)


class Cli(Base):
    def test_run_without_its_inputs_is_a_named_exit_one(self):
        self.assertEqual(bootstrap.main(["run"]), 1)

    def test_with_auth_is_a_flag_of_the_cli_and_off_by_default(self):
        parsed = []
        with mock.patch.object(bootstrap, "run", lambda ctx, only=None, auth=False: parsed.append((only, auth)) or bootstrap.Report()):
            argv = ["run", "--product-root", str(self.machine.base), "--runtime-cache", "c", "--universal", "u", "--universal-docs", "A.md"]
            with mock.patch.dict("os.environ", {"LOCALAPPDATA": str(self.machine.base)}):
                self.assertEqual(bootstrap.main(argv), 0)
                self.assertEqual(bootstrap.main([*argv, "--with-auth"]), 0)
        self.assertEqual(parsed, [(None, False), (None, True)])


if __name__ == "__main__":
    unittest.main()
