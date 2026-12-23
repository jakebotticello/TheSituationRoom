"""distro.preview.bootstrap: the preview setup's probe-then-act stages, against a fake machine.

    python -m unittest room.tests.test_preview_bootstrap

No process runs, no port is opened and no real LOCALAPPDATA is read: the runner, the listener probe, the clock and the sleep are the Ctx's own doors,
and the fake answers them from a dict of what the "machine" holds. The vendor CLI's status body is a PLACEHOLDER shape ([UNMEASURED]; see
bootstrap.VENDOR_CLI), so these tests pin the classification rule, not a measured vendor output.
"""
import json
import os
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
        self.codex_status = (0, "Logged in using ChatGPT")        # `codex login status`: exit 0 and a line on stderr when logged in (read from its source)
        self.local = base / "local" / "TSaR"
        self.install_code = 0
        self.pick = None                                         # the alternate switchboard port a fake install picks and saves (None: the default)
        self.pin_code = 0
        self.room_up, self.restart_code, self.status_text, self.status_code, self.stop_done, self.widen_code = False, 0, None, 0, False, 0      # the bundled room's lifecycle owner, and the widen writer
        self.register_room = True                                # the host registers the bundled room on the clone when the install starts it
        self.restarts = []
        self.ancestor = False                                    # whether the installed ref is part of the clone's history
        self.envs = []                                           # the env each room.* child was given
        self.installed = []
        self.python = base / "python.exe"
        self.python.write_text("", encoding="utf-8")
        self.git = base / "tools" / "git.exe"                    # the recorded absolute git: every git call must name this file
        self.git.parent.mkdir()
        self.git.write_text("", encoding="utf-8")

    def machine_file(self, name, doc):
        path = self.local / "machine" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc), encoding="utf-8")

    def runner(self, argv, timeout=None, cwd=None, env=None):
        self.calls.append(list(argv))
        tail = argv[1:]
        if tail[:1] == ["-m"] and tail[1] in ("room.install", "room.init", "room.pin_codex", "room.vendor_mcp", "room.bundled_room", "room.room_tasks"):
            self.envs.append(env)
        if argv[0] == str(self.git):
            if "merge-base" in argv:
                return (0 if self.ancestor else 1), ""
            if "--git-path" in argv:
                return 0, ".git/info/exclude"
            return 0, SHA
        if argv[0] == "git":
            raise AssertionError(f"a bare git was run: {argv}")
        if argv[0] == "where.exe":
            return 1, argv[1]
        if tail[:2] == ["-m", "room.install"] and "--status" in tail:
            return 0, json.dumps({"current": {"ref": self.ref, "error": None}, "installed": []})
        if tail[:2] == ["-m", "room.install"]:
            if self.install_code:
                return self.install_code, "boom"
            self.ref = SHA
            saved = self.local / "machine" / "ports.json"        # ports.resolve: a saved pair is kept, a held default gets another pair saved
            kept = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() and not self.pick else None
            port = self.pick or (kept["switchboard"] if kept else bootstrap.HOST_PORT)
            if self.pick:                                        # only the picked host listens
                self.machine_file("ports.json", {"switchboard": port, "steward": port + 1})
                self.ports.discard(bootstrap.HOST_PORT)
            self.ports.add(port)
            trigger = json.loads((self.local / "machine" / "bundled_room.json").read_text(encoding="utf-8"))
            self.machine_file("bundled_room.json", {**trigger, "state": "seeded"})
            if self.register_room:
                self.machine_file("rooms.json", {"version": 1, "rooms": {"tsar": {"project_dir": str(self.base / "clone")}}})
            chosen = {"switchboard": port, "steward": port + 1, "source": "picked" if self.pick else "saved" if kept else "default"}
            return 0, json.dumps({"action": "installed", "sha": SHA, "ports": chosen})
        if tail[:2] == ["-m", "room.bundled_room"] and tail[2] == "widen":
            if self.widen_code:
                return self.widen_code, "refused"
            config = json.loads((self.local / "machine" / "config.json").read_text(encoding="utf-8"))
            trigger = json.loads((self.local / "machine" / "bundled_room.json").read_text(encoding="utf-8"))
            if tail[3] not in (trigger["preference"], "both"):                                # the writer refuses before any write
                return 1, "bundled_room: this narrows or swaps the selection, which setup never does"
            self.machine_file("config.json", {**config, "vendors": tail[3]})                  # the writer's order: config first, then the seed
            self.machine_file("bundled_room.json", {**trigger, "preference": tail[3]})
            return 0, json.dumps({"action": "widened"})
        if tail[:2] == ["-m", "room.room_tasks"]:
            if tail[2] == "status":                              # the owner's RoomState object (room_tasks.ps1): up, occupied, error, task_state
                owner = {"id": tail[3], "up": self.room_up, "occupied": self.room_up, "error": None, "task_state": "Running" if self.room_up else "Missing"}
                return self.status_code, self.status_text if self.status_text is not None else json.dumps(owner)
            self.restarts.append(tail[3])
            if self.restart_code:
                self.room_up = self.room_up and not self.stop_done           # a restart whose stop completed and whose start failed leaves the room down
                return self.restart_code, "restart failed"
            self.room_up = True
            return 0, json.dumps({"id": tail[3], "up": True})
        if tail[:2] == ["-m", "room.init"]:
            product = tail[tail.index("--product-root") + 1]
            preference = tail[tail.index("--provider") + 1]
            first = "codex" if preference == "codex" else "claude"              # what room.init derives (bundled_room.first_for)
            self.machine_file("config.json", {"product_root": product, "vendors": preference})
            self.machine_file("bundled_room.json", {"version": 1, "state": "pending", "create_id": None, "reason": None, "roster": [],
                                                    "preference": preference, "first": first})
            return 0, json.dumps({"action": "seeded"})
        if tail[:2] == ["-m", "room.pin_codex"]:
            if self.pin_code:
                return self.pin_code, "schema generation failed"
            config = json.loads((self.local / "machine" / "config.json").read_text(encoding="utf-8"))
            self.machine_file("config.json", {**config, "codex_pin": {"exe": tail[tail.index("--exe") + 1], "exe_sha256": "A" * 64, "schema_sha256": "B" * 64}})
            return 0, json.dumps({"action": "set"})
        if tail[:2] == ["-m", "room.vendor_mcp"]:
            vendor = tail[2].lstrip("-")
            return 0, json.dumps({vendor: "unchanged"})
        if argv[1:3] == ["auth", "status"] and argv[0] == str(self.exe("claude")):
            return self.status
        if argv[1:3] == ["login", "status"] and argv[0] == str(self.exe("codex")):
            return self.codex_status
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
                    universal_docs=("A.md", "B.md"), git=str(self.git), local=self.local, runner=self.runner, popen=self.popen, install=self.install_cli,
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
        self.assertEqual(list(report.rows), ["check", "deps", "seed", "install", "host", "room"])
        self.assertEqual(self.machine.stage_results(report), {"check": "skipped", "deps": "skipped", "seed": "done", "install": "done", "host": "skipped", "room": "skipped"})
        self.assertFalse([c for c in self.machine.calls if c[1:2] == ["auth"]])
        self.assertEqual(self.machine.installed, [])                                  # the vendor CLI is the app's to install, never the default run's
        row = self.state(ctx)["stages"]["install"]
        self.assertEqual(set(row), {"result", "hint", "detail", "seconds"})

    def test_with_auth_the_run_continues_into_auth_and_connect_for_the_first_provider(self):
        report = bootstrap.run(self.machine.ctx(), auth=True)
        self.assertEqual(report.code, 0)
        self.assertEqual(list(report.rows), ["check", "deps", "seed", "install", "host", "room", "cli:claude", "auth:claude", "connect:claude"])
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
        self.assertEqual(init[init.index("--preview"):], ["--preview", "--provider", "claude"])
        install = next(c for c in self.machine.calls if c[1:3] == ["-m", "room.install"] and "--status" not in c)
        self.assertEqual(install[3:], [SHA, "--runtime-cache", str(self.machine.base / "cache"), "--start-host", "--force-host"])      # the resolved commit, never a moving name

    def test_a_second_run_reseeds_nothing_and_applies_the_install_again_with_the_host_forced(self):
        bootstrap.run(self.machine.ctx())
        seeds = len([c for c in self.machine.calls if "room.init" in c])
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual(self.machine.stage_results(report)["seed"], "skipped")
        self.assertEqual(self.machine.stage_results(report)["install"], "done")           # never "skipped": a stale host is only fixed by applying it
        self.assertEqual(len([c for c in self.machine.calls if "room.init" in c]), seeds)
        installs = [c for c in self.machine.calls if c[1:3] == ["-m", "room.install"] and "--status" not in c]
        self.assertEqual((len(installs), all("--force-host" in c for c in installs)), (2, True))


class Conflicts(Base):
    def test_a_held_default_port_with_no_install_is_not_refused_and_the_install_picks_another(self):
        self.machine.ports.add(bootstrap.HOST_PORT)               # a stranger holds 8780; room.install routes around it
        self.machine.pick = 8775
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual(report.code, 0)
        self.assertEqual(self.machine.stage_results(report)["check"], "skipped")
        self.assertTrue([c for c in self.machine.calls if c[1:3] == ["-m", "room.install"] and "--status" not in c])

    def test_the_install_row_reports_the_ports_it_chose_or_kept(self):
        self.machine.pick = 8775
        ctx = self.machine.ctx()
        bootstrap.run(ctx)
        self.assertEqual(self.state(ctx)["stages"]["install"]["detail"], "host port 8775, steward port 8776 (chosen)")
        self.machine.pick = None
        ctx = self.machine.ctx()
        bootstrap.run(ctx)
        self.assertEqual(self.state(ctx)["stages"]["install"]["detail"], "host port 8775, steward port 8776 (kept)")      # a second install keeps the saved pair

    def test_the_host_probe_follows_the_port_the_install_saved_not_the_default(self):
        self.machine.pick = 8775                                  # only 8775 listens after the install: 8780 does not
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual((report.code, self.machine.ports), (0, {8775}))
        self.assertEqual(self.machine.stage_results(report)["host"], "skipped")

    def test_an_installed_version_that_is_not_part_of_this_clone_is_refused_and_not_replaced(self):
        self.machine.ref = OTHER
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual(report.code, 1)
        self.assertIn("not an earlier version of this clone", report.rows["check"]["detail"])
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

    def test_narrowing_and_a_swap_are_named_refusals_and_change_nothing(self):
        for held, wanted in ((("claude", "codex"), ("claude",)), (("claude", "codex"), ("codex",)), (("claude",), ("codex",)), (("codex",), ("claude",))):
            with self.subTest(held=held, wanted=wanted):
                self.setUp()
                bootstrap.run(self.machine.ctx(providers=held))
                before = {name: (self.machine.local / "machine" / name).read_bytes() for name in ("config.json", "bundled_room.json")}
                report = bootstrap.run(self.machine.ctx(providers=wanted))
                self.assertEqual((report.code, list(report.rows)[-1]), (1, "seed"))
                self.assertIn("narrows or swaps the selection", report.rows["seed"]["detail"])          # the writer's own words: setup keeps no copy of the rule
                self.assertEqual({name: (self.machine.local / "machine" / name).read_bytes() for name in before}, before)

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
        detail = report.rows["install"]["detail"]
        self.assertIn(f"requested {SHA[:8]}, selected none, host not answering", detail)         # read back from room.install --status, not assumed
        for claim in ("untouched", "did not select"):
            self.assertNotIn(claim, detail + report.rows["install"]["hint"])

    def test_a_failure_after_the_new_version_was_selected_reports_the_selection_it_left(self):
        real = self.machine.runner

        def selects_then_fails(argv, timeout=None, cwd=None, env=None):
            if argv[1:3] == ["-m", "room.install"] and "--status" not in argv:
                real(argv, timeout, cwd, env)                    # the new version is selected and the host listens, then the steward move fails
                return 1, "steward move failed"
            return real(argv, timeout, cwd, env)

        report = bootstrap.run(self.machine.ctx(runner=selects_then_fails))
        self.assertEqual(report.code, 2)
        self.assertIn(f"requested {SHA[:8]}, selected {SHA[:8]}, host answering", report.rows["install"]["detail"])

    def test_the_failure_report_reads_the_host_on_the_port_the_install_saved(self):
        real = self.machine.runner
        self.machine.pick = 8775

        def picks_then_fails(argv, timeout=None, cwd=None, env=None):
            out = real(argv, timeout, cwd, env)
            return (1, "steward move failed") if argv[1:3] == ["-m", "room.install"] and "--status" not in argv else out

        report = bootstrap.run(self.machine.ctx(runner=picks_then_fails))
        self.assertEqual(report.code, 2)
        self.assertIn(f"selected {SHA[:8]}, host answering", report.rows["install"]["detail"])

    def test_an_unreadable_status_after_a_failed_install_says_the_selection_is_unconfirmed(self):
        real = self.machine.runner

        def no_status(argv, timeout=None, cwd=None, env=None):
            out = real(argv, timeout, cwd, env)
            if argv[1:3] == ["-m", "room.install"] and "--status" not in argv:
                tried.append(argv)
            if tried and argv[1:3] == ["-m", "room.install"] and "--status" in argv:
                return 1, "not json"                              # the read-back after the failed install
            return out

        tried = []

        self.machine.install_code = 1
        report = bootstrap.run(self.machine.ctx(runner=no_status))
        self.assertEqual(report.code, 2)
        self.assertIn("selection is unconfirmed", report.rows["install"]["detail"])

    def test_a_host_that_never_comes_up_fails_after_its_bound(self):
        self.machine.ports.clear()
        real = self.machine.runner

        def no_listener(argv, timeout=None, cwd=None, env=None):
            out = real(argv, timeout, cwd, env)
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
        def absent(argv, timeout=None, cwd=None, env=None):
            if argv[1:3] == ["auth", "status"]:
                raise FileNotFoundError("no claude")
            return self.machine.runner(argv, timeout, cwd, env)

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
        with self.assertRaises(bootstrap.Refusal):                                       # a provider with no sign-in command at all
            bootstrap.start_login("gemini", broken, self.machine.local)
        with self.assertRaises(bootstrap.Failed):                                        # Codex has one now; with no recorded CLI it will not start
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

        def refuses(argv, timeout=None, cwd=None, env=None):
            return (0, json.dumps({"claude": "refused: a different entry"})) if "room.vendor_mcp" in argv else real(argv, timeout, cwd, env)

        report = bootstrap.run(self.machine.ctx(runner=refuses), auth=True)
        self.assertEqual((report.code, report.rows["connect:claude"]["result"]), (1, "refused"))


class Providers(Base):
    def test_both_runs_auth_and_connect_for_claude_only_and_pins_codex_before_the_host(self):
        report = bootstrap.run(self.machine.ctx(providers=("claude", "codex")), auth=True)
        self.assertEqual([n for n in report.rows if ":" in n], ["cli:codex", "pin:codex", "cli:claude", "auth:claude", "connect:claude"])
        self.assertEqual(list(report.rows)[:7], ["check", "deps", "seed", "cli:codex", "pin:codex", "install", "host"])

    def test_a_codex_first_run_reads_codex_status_through_its_recorded_exe_and_connects_it(self):
        report = bootstrap.run(self.machine.ctx(providers=("codex",)), auth=True)
        self.assertEqual(report.code, 0)
        self.assertEqual(list(report.rows), ["check", "deps", "seed", "cli:codex", "pin:codex", "install", "host", "room", "auth:codex", "connect:codex"])
        self.assertIn([str(self.machine.exe("codex")), "login", "status"], self.machine.calls)
        init = next(c for c in self.machine.calls if c[1:3] == ["-m", "room.init"])
        self.assertEqual(init[init.index("--provider"):], ["--provider", "codex"])
        self.assertEqual(list(report.rows).count("cli:codex"), 1)                       # the auth branch adds no second cli stage for a pinned provider

    def test_the_preference_is_the_selection_and_the_first_provider_is_derived_from_it(self):
        self.assertEqual([self.machine.ctx(providers=p).preference for p in (("claude",), ("codex",), ("codex", "claude"))], ["claude", "codex", "both"])
        self.assertEqual([self.machine.ctx(providers=p).oc_vendor for p in (("claude",), ("codex",), ("codex", "claude"), ("claude", "codex"))],
                         ["claude", "codex", "claude", "claude"])                        # Codex only for a Codex-only selection, never first by position
        for kw in ({"providers": ()}, {"providers": ("gemini",)}, {"providers": ("claude", "claude")}):
            with self.subTest(kw=kw), self.assertRaises(bootstrap.Refusal):
                self.machine.ctx(**kw)


class CodexPin(Base):
    def test_a_codex_run_installs_then_pins_the_recorded_exe_before_install_and_the_host(self):
        ctx = self.machine.ctx(providers=("codex",))
        report = bootstrap.run(ctx)
        self.assertEqual((report.code, list(report.rows)), (0, ["check", "deps", "seed", "cli:codex", "pin:codex", "install", "host", "room"]))
        self.assertEqual(self.machine.installed, ["codex"])
        pin = next(c for c in self.machine.calls if c[1:3] == ["-m", "room.pin_codex"])
        self.assertEqual(pin[3:], ["--exe", str(self.machine.exe("codex"))])              # the recorded exe, no --replace
        order = [c[1:3] for c in self.machine.calls if c[1:3] in (["-m", "room.pin_codex"], ["-m", "room.install"]) and "--status" not in c]
        self.assertEqual(order[:2], [["-m", "room.pin_codex"], ["-m", "room.install"]])   # the pin is written before the host can start
        self.assertFalse([c for c in self.machine.calls if c[1:2] == ["auth"]])

    def test_claude_only_has_no_cli_or_pin_stage(self):
        report = bootstrap.run(self.machine.ctx())
        self.assertFalse([n for n in report.rows if ":" in n])
        self.assertFalse([c for c in self.machine.calls if "room.pin_codex" in c])

    def test_a_second_run_with_the_pin_in_place_pins_nothing_again(self):
        bootstrap.run(self.machine.ctx(providers=("codex",)))
        before = len(self.machine.installed)
        report = bootstrap.run(self.machine.ctx(providers=("codex",)))
        self.assertEqual(self.machine.stage_results(report)["pin:codex"], "skipped")
        self.assertEqual(len([c for c in self.machine.calls if "room.pin_codex" in c]), 1)
        self.assertEqual(len(self.machine.installed), before)                             # the recorded CLI is present: install_step is not asked again

    def test_a_different_pin_already_set_is_a_named_refusal_and_nothing_is_replaced(self):
        bootstrap.run(self.machine.ctx(providers=("codex",)))
        config = json.loads((self.machine.local / "machine" / "config.json").read_text(encoding="utf-8"))
        self.machine.machine_file("config.json", {**config, "codex_pin": {**config["codex_pin"], "exe": str(self.machine.base / "other" / "codex.exe")}})
        report = bootstrap.run(self.machine.ctx(providers=("codex",)))
        self.assertEqual((report.code, report.rows["pin:codex"]["result"]), (1, "refused"))
        self.assertIn("different build", report.rows["pin:codex"]["detail"])
        self.assertNotIn("install", report.rows)

    def test_a_failed_pin_is_exit_two_and_the_host_is_never_started(self):
        self.machine.pin_code = 1
        report = bootstrap.run(self.machine.ctx(providers=("codex",)))
        self.assertEqual((report.code, list(report.rows)[-1]), (2, "pin:codex"))
        self.assertFalse([c for c in self.machine.calls if c[1:3] == ["-m", "room.install"] and "--status" not in c])


class Update(Base):
    def test_an_older_installed_version_in_this_clones_history_is_updated(self):
        self.machine.ref, self.machine.ancestor = OTHER, True
        self.machine.ports.add(bootstrap.HOST_PORT)
        self.machine.machine_file("config.json", {"product_root": str(self.machine.base / "clone"), "vendors": "claude"})
        self.machine.machine_file("bundled_room.json", {"version": 1, "state": "seeded", "create_id": "ab" * 16, "reason": None, "roster": [],
                                                        "preference": "claude", "first": "claude"})
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual((report.code, self.machine.stage_results(report)),
                         (0, {"check": "skipped", "deps": "skipped", "seed": "skipped", "install": "done", "host": "skipped", "room": "skipped"}))
        install = next(c for c in self.machine.calls if c[1:3] == ["-m", "room.install"] and "--status" not in c)
        self.assertEqual(install[3], SHA)
        self.assertIn("merge-base", next(c for c in self.machine.calls if c[0] == str(self.machine.git) and "merge-base" in c))
        self.assertEqual(self.machine.ref, SHA)
        trigger = json.loads((self.machine.local / "machine" / "bundled_room.json").read_text(encoding="utf-8"))
        self.assertEqual(trigger["create_id"], "ab" * 16)                                 # the seed is never redone

    def test_the_same_version_runs_the_install_again_whether_its_host_is_running_or_stopped(self):
        bootstrap.run(self.machine.ctx())
        for host_running in (True, False):
            with self.subTest(host_running=host_running):
                self.machine.ports.clear()
                self.machine.ports.update({bootstrap.HOST_PORT} if host_running else set())
                report = bootstrap.run(self.machine.ctx())
                self.assertEqual((report.code, self.machine.stage_results(report)["install"]), (0, "done"))

    def test_the_sample_rooms_files_are_excluded_in_the_clone_adding_only_the_missing_lines(self):
        exclude = self.machine.base / "clone" / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True)
        exclude.write_text("# mine\n/CLAUDE.md", encoding="utf-8")                        # the person's own line, and no final newline
        bootstrap.run(self.machine.ctx())
        bootstrap.run(self.machine.ctx())
        self.assertEqual(exclude.read_text(encoding="utf-8").splitlines(), ["# mine", *bootstrap.ROOM_FILES])

    def test_every_git_call_and_every_room_child_uses_the_recorded_git(self):
        bootstrap.run(self.machine.ctx(providers=("claude", "codex")), auth=True)
        self.assertTrue([c for c in self.machine.calls if c[0] == str(self.machine.git)])
        self.assertFalse([c for c in self.machine.calls if c[0] == "git"])               # the fake raises on a bare git; none was run
        folder = str(self.machine.git.parent)
        self.assertTrue(self.machine.envs and all(env["PATH"].split(os.pathsep)[0] == folder for env in self.machine.envs))


class Widening(Base):
    """Claude -> Both and Codex -> Both are the one change a seeded machine takes, through the widen writer; the rest of the seed stays."""

    def seed_held(self, providers):
        ctx = self.machine.ctx(providers=providers)
        bootstrap.run(ctx)
        trigger = json.loads((self.machine.local / "machine" / "bundled_room.json").read_text(encoding="utf-8"))
        self.machine.machine_file("bundled_room.json", {**trigger, "create_id": "ab" * 16})            # a seeded room that was created
        return trigger["first"]

    def held(self):
        read = lambda name: json.loads((self.machine.local / "machine" / name).read_text(encoding="utf-8"))
        return read("bundled_room.json"), read("config.json")

    def widen_calls(self):
        return [c for c in self.machine.calls if c[1:4] == ["-m", "room.bundled_room", "widen"]]

    def test_claude_to_both_and_codex_to_both_widen_and_keep_first_create_and_the_one_seed(self):
        for held, first in ((("claude",), "claude"), (("codex",), "codex")):
            with self.subTest(held=held):
                self.setUp()
                self.assertEqual(self.seed_held(held), first)
                report = bootstrap.run(self.machine.ctx(providers=("claude", "codex")))
                self.assertEqual((report.code, report.rows["seed"]["result"]), (0, "done"))
                self.assertEqual([c[4] for c in self.widen_calls()], ["both"])
                trigger, config = self.held()
                self.assertEqual((trigger["preference"], trigger["first"], trigger["create_id"], config["vendors"]), ("both", first, "ab" * 16, "both"))
                self.assertEqual(len([c for c in self.machine.calls if c[1:3] == ["-m", "room.init"]]), 1)       # never reseeded

    def test_an_unchanged_rerun_after_codex_to_both_accepts_the_kept_first_and_widens_nothing_more(self):
        self.seed_held(("codex",))
        bootstrap.run(self.machine.ctx(providers=("claude", "codex")))
        report = bootstrap.run(self.machine.ctx(providers=("claude", "codex")))
        self.assertEqual((report.code, report.rows["seed"]["result"]), (0, "skipped"))
        self.assertEqual(len(self.widen_calls()), 1)
        self.assertEqual(self.machine.ctx(providers=("claude", "codex")).oc_vendor, "codex")      # the chair stays on Codex though Claude is selected

    def test_a_machine_seeded_before_the_vendors_setting_takes_it_by_the_same_writer(self):
        self.seed_held(("claude",))
        config = self.held()[1]
        del config["vendors"]
        self.machine.machine_file("config.json", config)
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual((report.code, report.rows["seed"]["result"], [c[4] for c in self.widen_calls()]), (0, "done", ["claude"]))
        self.assertEqual(self.held()[1]["vendors"], "claude")

    def test_a_widen_the_last_run_left_half_done_is_finished(self):
        """The writer puts `vendors` in the config first, then the preference in the seed: config both over a single seed is that gap."""
        self.seed_held(("claude",))
        self.machine.machine_file("config.json", {**self.held()[1], "vendors": "both"})
        report = bootstrap.run(self.machine.ctx(providers=("claude", "codex")))
        self.assertEqual((report.code, [c[4] for c in self.widen_calls()]), (0, ["both"]))
        self.assertEqual((self.held()[0]["preference"], self.held()[1]["vendors"]), ("both", "both"))

    def test_a_vendors_setting_that_matches_neither_the_seed_nor_the_wanted_both_is_foreign_and_refused(self):
        for providers, vendors in ((("claude", "codex"), "codex"), (("claude",), "both"), (("claude",), "codex")):
            with self.subTest(providers=providers, vendors=vendors):
                self.setUp()
                self.seed_held(("claude",))
                self.machine.machine_file("config.json", {**self.held()[1], "vendors": vendors})
                report = bootstrap.run(self.machine.ctx(providers=providers))
                self.assertEqual((report.code, list(report.rows)[-1]), (1, "seed"))
                self.assertIn("vendors setting", report.rows["seed"]["detail"])
                self.assertFalse(self.widen_calls())

    def test_a_widen_the_writer_refuses_is_a_named_refusal_and_stops_before_the_install(self):
        self.seed_held(("claude",))
        self.machine.widen_code = 1
        report = bootstrap.run(self.machine.ctx(providers=("claude", "codex")))
        self.assertEqual((report.code, list(report.rows)[-1]), (1, "seed"))
        self.assertIn("widen refused", report.rows["seed"]["detail"])


class RoomRefresh(Base):
    """After the host, a bundled room its lifecycle owner proves RUNNING is restarted so it reads the current machine config; a stopped one stays stopped."""

    def test_a_running_room_is_restarted_through_its_owner_after_the_install_and_the_host(self):
        bootstrap.run(self.machine.ctx())
        self.machine.room_up = True
        self.machine.calls.clear()
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual((report.code, report.rows["room"]["result"], self.machine.restarts), (0, "done", ["tsar"]))
        kinds = [c[2] for c in self.machine.calls if c[1] == "-m" and c[2] in ("room.install", "room.room_tasks") and "--status" not in c]
        self.assertEqual(kinds, ["room.install", "room.room_tasks", "room.room_tasks"])            # install, then status, then restart

    def test_a_stopped_room_stays_stopped_and_so_does_a_machine_with_no_registered_room(self):
        bootstrap.run(self.machine.ctx())
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual((report.rows["room"]["result"], self.machine.restarts), ("skipped", []))
        self.machine.register_room = False
        self.machine.machine_file("rooms.json", {"version": 1, "rooms": {"other": {"project_dir": str(self.machine.base / "elsewhere")}}})
        self.machine.room_up = True
        self.machine.calls.clear()
        report = bootstrap.run(self.machine.ctx())
        self.assertEqual((report.rows["room"]["result"], self.machine.restarts), ("skipped", []))
        self.assertFalse([c for c in self.machine.calls if "room.room_tasks" in c])

    def test_a_status_that_cannot_be_read_fails_by_name_and_restarts_nothing(self):
        bootstrap.run(self.machine.ctx())
        for text in ("not json", json.dumps({"id": "tsar"}), json.dumps({"up": "yes"}), ""):
            with self.subTest(text=text):
                self.machine.status_text = text
                report = bootstrap.run(self.machine.ctx())
                self.assertEqual((report.code, list(report.rows)[-1], report.rows["room"]["result"]), (2, "room", "failed"))
                self.assertEqual(self.machine.restarts, [])

    def test_an_owner_answer_that_is_not_a_clean_stopped_or_running_fails_by_name_and_restarts_nothing(self):
        """The owner's real RoomState can exit 0 with an error, a port held by another room or several listeners, or a Running task with nothing answering."""
        bootstrap.run(self.machine.ctx())
        wrong = {"id": "tsar", "up": False, "occupied": True, "error": "port 8790 reports room_id 'other', expected 'tsar'", "task_state": "Ready"}
        cases = ({**wrong}, {**wrong, "error": "port 8790 has multiple listeners"}, {**wrong, "error": "port 8790 answered without a readable room identity: x"},
                 {**wrong, "error": None}, {"id": "tsar", "up": False, "occupied": False, "error": None, "task_state": "Running"},
                 {"id": "tsar", "up": True, "occupied": True, "error": "port 8790 has multiple listeners", "task_state": "Running"})
        for owner in cases:
            with self.subTest(owner=owner):
                self.machine.status_text = json.dumps(owner)
                report = bootstrap.run(self.machine.ctx())
                self.assertEqual((report.code, list(report.rows)[-1], report.rows["room"]["result"]), (2, "room", "failed"))
                self.assertEqual(self.machine.restarts, [])
        self.machine.status_text, self.machine.status_code = json.dumps({"id": "tsar", "up": True, "occupied": True, "error": None, "task_state": "Running"}), 1
        self.assertEqual(bootstrap.run(self.machine.ctx()).code, 2)             # a valid object with a non-zero exit is not trusted either
        self.assertEqual(self.machine.restarts, [])

    def test_a_clean_stopped_answer_is_a_stopped_room_whatever_its_task_state(self):
        bootstrap.run(self.machine.ctx())
        for task in ("Missing", "Ready", "Disabled"):
            with self.subTest(task=task):
                self.machine.status_text = json.dumps({"id": "tsar", "up": False, "occupied": False, "error": None, "task_state": task})
                report = bootstrap.run(self.machine.ctx())
                self.assertEqual((report.code, report.rows["room"]["result"], self.machine.restarts), (0, "skipped", []))

    def test_a_restart_whose_stop_succeeded_and_start_failed_is_a_named_failure_and_the_stopped_room_is_never_started(self):
        bootstrap.run(self.machine.ctx())
        self.machine.room_up, self.machine.restart_code, self.machine.stop_done = True, 1, True
        report = bootstrap.run(self.machine.ctx())
        row = report.rows["room"]
        self.assertEqual((report.code, row["result"], self.machine.room_up), (2, "failed", False))
        self.assertIn("cockpit", row["hint"])
        self.assertIn("may now be stopped", row["detail"])
        for claim in ("untouched", "run setup again", "retries", "repair"):
            self.assertNotIn(claim, row["detail"] + row["hint"])
        report = bootstrap.run(self.machine.ctx())                        # the person's stopped room stays stopped: nothing starts it
        self.assertEqual((report.code, report.rows["room"]["result"], self.machine.restarts), (0, "skipped", ["tsar"]))

    def test_widening_a_running_room_restarts_it_so_it_reads_the_new_selection(self):
        bootstrap.run(self.machine.ctx())
        self.machine.room_up = True
        report = bootstrap.run(self.machine.ctx(providers=("claude", "codex")))
        self.assertEqual((report.code, self.machine.restarts), (0, ["tsar"]))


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

    def test_git_is_a_recorded_file_and_the_oc_vendor_flag_is_gone(self):
        argv = ["run", "--product-root", str(self.machine.base), "--runtime-cache", "c", "--universal", "u", "--universal-docs", "A.md"]
        with mock.patch.dict("os.environ", {"LOCALAPPDATA": str(self.machine.base)}), mock.patch.object(bootstrap, "run", lambda ctx, only=None, auth=False: bootstrap.Report()):
            self.assertEqual(bootstrap.main([*argv, "--git", str(self.machine.base / "no" / "git.exe")]), 1)      # not a file: a named refusal
            self.assertEqual(bootstrap.main([*argv, "--git", str(self.machine.git)]), 0)
            with self.assertRaises(SystemExit):
                bootstrap.main([*argv, "--oc-vendor", "claude"])                                                   # the first provider is derived, never passed


if __name__ == "__main__":
    unittest.main()
