"""P54-29: Settings > Logins. Each service's status output is reduced to {state, account} and dropped; a probe that fails, times out or prints an
unknown shape reads `unknown`, never `signed_out` (only Claude's `loggedIn: false` says signed out); the login window opens a constant argv; the
cockpit POST takes exactly one listed service and refuses anything else by name. The outputs below are the shapes the CLIs printed on the build
box, with the names and ids replaced.

    python -m unittest room.tests.test_logins
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import logins
from room.server import make_server
from room.store import Store

PLANT = "SECRETPLANT123"
CLAUDE_IN = json.dumps({"loggedIn": True, "authMethod": "claude.ai", "email": "pat@example.com", "orgId": PLANT, "subscriptionType": "max"})
GH_OUT = ("github.com\n  ✓ Logged in to github.com account first-user (keyring)\n  - Active account: false\n  - Git operations protocol: https\n"
          f"  - Token: gho_****\n  - Token scopes: 'repo'\n\n  ✓ Logged in to github.com account second-user (keyring)\n  - Active account: true\n"
          f"  - Git operations protocol: https\n  - Token: gho_{PLANT}\n")
SUPA_OUT = "   ID                   | NAME \n  ----------------------|------------------------------\n   aaaabbbbccccdddd | One \n   eeeeffffgggghhhh | Two \n"


def done(out="", code=0, err=""):
    return subprocess.CompletedProcess([], code, out, err)


def runs(out="", code=0, err=""):
    return mock.Mock(return_value=done(out, code, err))


def which_for(*names):
    return lambda name, **kw: f"C:/tools/{name}.exe" if name in names else None


def claude_at(path="C:/tools/claude.exe"):
    """Claude is found by cli_path (the lookup the seats launch with, preview pin included), not by an injected `which`: this stands in for it."""
    return mock.patch.object(logins.cli_path, "find", return_value=path)


class Parse(unittest.TestCase):
    def one(self, service, out, code=0, **kw):
        with claude_at():
            row = logins.probe(service, run=runs(out, code), which=which_for("claude", "gh", "supabase", "railway", "codex"), env={"PATH": "x"}, **kw)
        self.assertEqual(sorted(row), ["account", "label", "service", "state", "why"])
        self.assertNotIn(PLANT, json.dumps(row), "raw CLI text reached the row")
        return row

    def test_claude(self):
        row = self.one("claude", CLAUDE_IN)
        self.assertEqual((row["state"], row["account"]), ("signed_in", "pat@example.com"))
        self.assertEqual(self.one("claude", json.dumps({"loggedIn": False}), 1)["state"], "signed_out")
        for bad in ("", "not json", "[]", json.dumps({"loggedIn": "yes"}), json.dumps({"email": "pat@example.com"})):
            with self.subTest(bad=bad):
                self.assertEqual(self.one("claude", bad)["state"], "unknown")
        self.assertEqual(self.one("claude", CLAUDE_IN, 1)["state"], "unknown", "a signed-in body on a failed exit is not a signed-in row")

    def test_codex_never_echoes_its_line(self):
        self.assertEqual(self.one("codex", "Logged in using ChatGPT\n")["account"], "ChatGPT")
        notice = "Authentication is checked when you send a request."
        for shape in ("sk-proj-***ABCDE", "***"):      # safe_format_key: first 8 + *** + last 5, or *** for a key of 13 characters or fewer
            with self.subTest(shape=shape):
                for text in (f"API key configured - {shape}\n{notice}\n", f"API key configured - {shape}\r\n{notice}\r\n"):
                    row = self.one("codex", text)
                    self.assertEqual((row["state"], row["account"]), ("signed_in", "API key"))
        for bad in (f"API key configured - sk-proj-***ABCDE\n{notice} extra", f"API key configured - sk-proj-***ABCDE\n{notice}\nsecond line",
                    f"API key configured - sk-proj-***ABCDE extra\n{notice}", f"API key configured - sk-proj-***ABCDE", f"Logged in using an API key - sk-{PLANT}\n",
                    f"API key configured - sk-{PLANT}\n{notice}", f"API key configured - sk-proj-***ABCDE\n{notice}\nLogged in using ChatGPT",
                    f"Logged in using ChatGPT\n{notice}", f"API key configured - sk-proj-***ABCDE\n"):
            with self.subTest(bad=bad):
                self.assertEqual(self.one("codex", bad)["state"], "unknown", "the API-key line plus anything else, or a key that is not masked, reads unknown")
        for out, code in (("Not logged in\n", 1), ("", 1), ("Logged in using ChatGPT\n", 1), ("weird", 0), ("Logged in using an access token\n", 0),
                          ("Logged in\n", 0), ("Logged in using ChatGPT (expired)\n", 0), ("Logged in using ChatGPTs\n", 0)):
            with self.subTest(out=out, code=code):
                self.assertEqual(self.one("codex", out, code)["state"], "unknown", "only a verified signed-in shape is read; the rest is unknown")

    def test_codex_status_may_arrive_on_stderr(self):
        """The room's pinned Codex build prints `login status` on stderr (measured live on the build box); stdout wins when it has text."""
        run = runs("", 0, "Logged in using ChatGPT\n")
        row = logins.probe("codex", run=run, which=which_for("codex"), env={"PATH": "x"})
        self.assertEqual((row["state"], row["account"]), ("signed_in", "ChatGPT"))
        run = runs("", 1, "Not logged in\n")
        self.assertEqual(logins.probe("codex", run=run, which=which_for("codex"), env={"PATH": "x"})["state"], "unknown")
        run = runs("", 0, "Logged in using ChatGPT\n")
        self.assertEqual(logins.probe("railway", run=run, which=which_for("railway"), env={"PATH": "x"})["state"], "unknown", "another service's stderr is never read")

    def test_github_reads_the_active_account_only(self):
        row = self.one("github", GH_OUT)
        self.assertEqual((row["state"], row["account"]), ("signed_in", "second-user"))
        self.assertEqual(self.one("github", GH_OUT.replace("Active account: true", "Active account: false"), 1)["state"], "unknown")
        self.assertEqual(self.one("github", GH_OUT, 1)["state"], "unknown", "an active-account block on a failed exit is not a signed-in row")
        self.assertEqual(self.one("github", "You are not logged into any GitHub hosts.", 1)["state"], "unknown")
        self.assertEqual(self.one("github", "  X Failed to log in to github.com account x (keyring)\n  - Active account: true\n", 1)["state"], "unknown")

    def test_railway(self):
        row = self.one("railway", "Logged in as pat@example.com 👋\n")
        self.assertEqual((row["state"], row["account"]), ("signed_in", "pat@example.com"))
        self.assertEqual(self.one("railway", "Unauthorized. Please login", 1)["state"], "unknown")
        self.assertEqual(self.one("railway", "Logged in as not-an-email\n")["state"], "unknown")

    def test_supabase(self):
        row = self.one("supabase", SUPA_OUT)
        self.assertEqual((row["state"], row["account"]), ("signed_in", "2 organizations"))
        self.assertEqual(self.one("supabase", SUPA_OUT, 1)["state"], "unknown")
        self.assertEqual(self.one("supabase", "Access token not provided.", 1)["state"], "unknown")
        self.assertEqual(self.one("supabase", "")["state"], "unknown")

    def test_a_failed_probe_is_unknown_with_a_fixed_reason(self):
        for exc, why in ((subprocess.TimeoutExpired("claude", 20), "timed out"), (OSError(PLANT), "could not start")):
            with self.subTest(exc=type(exc).__name__), claude_at():
                row = logins.probe("claude", run=mock.Mock(side_effect=exc), env={})
                self.assertEqual(row["state"], "unknown")
                self.assertIn(why, row["why"])
                self.assertNotIn(PLANT, json.dumps(row))
        self.assertEqual(logins.probe("github", run=runs(), which=lambda n, **k: None, env={})["state"], "not_installed")
        with claude_at(None):       # cli_path answers None when nobody has Claude, or a preview pin is broken
            self.assertEqual(logins.probe("claude", run=runs(), env={})["state"], "not_installed")

    def test_the_argv_is_constant_and_gh_never_shows_a_token(self):
        for service, (_label, tail, _login) in logins.SPEC.items():
            run = runs(CLAUDE_IN)
            with claude_at():
                logins.probe(service, run=run, which=which_for("claude", "gh", "supabase", "railway", "codex"), env={"PATH": "x"})
            argv = run.call_args.args[0]
            self.assertEqual(argv[1:], list(tail), service)
            self.assertFalse(run.call_args.kwargs["shell"])
        self.assertNotIn("--show-token", [a for t in logins.SPEC.values() for a in t[1] + t[2]])

    def test_a_cmd_shim_runs_through_cmd_and_gh_drops_inherited_tokens(self):
        run = runs("Logged in as pat@example.com\n")
        logins.probe("railway", run=run, which=lambda n, **k: "C:/npm/railway.cmd", env={"PATH": "x"})
        self.assertEqual(run.call_args.args[0], ["cmd.exe", "/c", "C:/npm/railway.cmd", "whoami"])
        run = runs(GH_OUT)
        logins.probe("github", run=run, which=which_for("gh"), env={"GH_TOKEN": PLANT, "github_token": PLANT, "PATH": "x"})
        env = run.call_args.kwargs["env"]
        self.assertEqual([k for k in env if k.upper() in logins.TOKEN_ENV], [])
        self.assertEqual(env["GH_PROMPT_DISABLED"], "1")

    def test_probe_all_is_every_service_in_order(self):
        with mock.patch.object(logins, "probe", side_effect=lambda s, **k: {"service": s}):
            self.assertEqual([r["service"] for r in logins.probe_all()], list(logins.SERVICES))

    def test_an_unknown_service_is_refused(self):
        for fn in (logins.probe, logins.launch):
            with self.assertRaises(logins.LoginError):
                fn("aws")


class Launch(unittest.TestCase):
    def test_each_service_opens_its_own_login_in_its_own_console(self):
        """P54-29: the login is one `cmd /s /k ""<exe>" <fixed tail>"` string in a new console (the window stays up after the login ends; /s keeps the
        quoted path whole, F1/F2)."""
        for service, (_label, _status, login) in logins.SPEC.items():
            popen = mock.Mock()
            which = which_for("claude", "gh", "supabase", "railway", "codex")
            with claude_at():
                logins.launch(service, popen=popen, which=which, env={"PATH": "x"})
                exe = logins.find_exe(service, which, {"PATH": "x"})
            self.assertEqual(popen.call_args.args[0], f'cmd.exe /s /k ""{exe}" {" ".join(login)}"', service)
            kw = popen.call_args.kwargs
            self.assertEqual(kw["creationflags"], subprocess.CREATE_NEW_CONSOLE, service)
            self.assertEqual(kw["cwd"], tempfile.gettempdir(), service)
            for stream in ("stdin", "stdout", "stderr"):
                self.assertNotIn(stream, kw, "the new console owns its own handles")

    def test_an_npm_cmd_shim_goes_through_the_same_argv(self):
        """Railway installs as a .CMD shim: wt's own cmd.exe /c hop failed on it (0x80070002), so the shim path is just the exe in `cmd /k`, never a second branch."""
        shim = "C:/Users/someone/AppData/Roaming/npm/railway.CMD"
        popen = mock.Mock()
        logins.launch("railway", popen=popen, which=lambda n, **k: shim, env={"PATH": "x"})
        self.assertEqual(popen.call_args.args[0], f'cmd.exe /s /k ""{shim}" login"')
        self.assertEqual(popen.call_args.kwargs["creationflags"], subprocess.CREATE_NEW_CONSOLE)

    @unittest.skipUnless(sys.platform == "win32", "cmd.exe's own parsing")
    def test_the_launched_line_runs_stubs_under_paths_cmd_treats_specially(self):
        """P54-29 F1/F2 (Fable c545): the real cmd.exe parses the line launch() builds, so run it. /c stands in for /k (same parser, no console window).
        The stubs are a copied where.exe (the fixed tail `login` finds the empty file `login` in the run's cwd: exit 0) and a .cmd; nothing is a
        vendor login and nothing reads a credential."""
        where = os.path.join(os.environ["SystemRoot"], "System32", "where.exe")
        with tempfile.TemporaryDirectory() as root:
            open(os.path.join(root, "login"), "w").close()
            for name in ("p a", "p (x86) @a", "s;c,e=d"):
                folder = os.path.join(root, name)
                os.makedirs(folder)
                stub_exe, stub_cmd = os.path.join(folder, "stub.exe"), os.path.join(folder, "stub.CMD")
                shutil.copy(where, stub_exe)
                with open(stub_cmd, "w") as f:
                    f.write("@echo STUB_RAN %*\r\n")
                for service, exe, expect in (("supabase", stub_exe, "login"), ("railway", stub_cmd, "STUB_RAN login")):
                    ran = []

                    def popen(argv, **kw):
                        line = argv if isinstance(argv, str) else subprocess.list2cmdline(argv)
                        ran.append(subprocess.run(line.replace(" /k ", " /c ", 1), capture_output=True, text=True, timeout=20, cwd=root, env=kw["env"]))
                    with self.subTest(folder=name, exe=os.path.basename(exe)):
                        logins.launch(service, popen=popen, which=lambda n, exe=exe, **k: exe, env=dict(os.environ))
                        out = ran[0].stdout + ran[0].stderr
                        self.assertNotIn("not recognized", out)
                        self.assertIn(expect, out)
                        self.assertEqual(ran[0].returncode, 0, out)

    def test_the_login_window_gets_the_probes_environment_minus_gh_tokens(self):
        """gh's login must not inherit the daemon's GH_TOKEN / GITHUB_TOKEN (the probe strips them); the probe's no-prompt switches are not passed on."""
        popen = mock.Mock()
        logins.launch("github", popen=popen, which=which_for("gh"), env={"GH_TOKEN": PLANT, "github_token": PLANT, "PATH": "x"})
        env = popen.call_args.kwargs["env"]
        self.assertEqual(env, {"PATH": "x"})
        popen = mock.Mock()
        logins.launch("railway", popen=popen, which=which_for("railway"), env={"GH_TOKEN": "kept", "PATH": "x"})
        self.assertEqual(popen.call_args.kwargs["env"], {"GH_TOKEN": "kept", "PATH": "x"}, "only gh's login drops the tokens")

    def test_refusals_say_why(self):
        with self.assertRaisesRegex(logins.LoginError, "not installed"):
            logins.launch("github", popen=mock.Mock(), which=lambda n, **k: None, env={})
        for bad in "&|^%<>":
            with self.subTest(char=bad):
                popen = mock.Mock()
                with self.assertRaisesRegex(logins.LoginError, "cmd.exe would run"):
                    logins.launch("github", popen=popen, which=lambda n, bad=bad, **k: f"C:/a{bad}b/gh.exe", env={})
                popen.assert_not_called()
        logins.launch("github", popen=mock.Mock(), which=lambda n, **k: "C:/a;b/gh.exe", env={})      # ';' meant something to wt, not to cmd
        with self.assertRaisesRegex(logins.LoginError, "OSError") as ctx:
            logins.launch("github", popen=mock.Mock(side_effect=OSError(PLANT)), which=which_for("gh"), env={})
        self.assertNotIn(PLANT, str(ctx.exception))


class Route(unittest.TestCase):
    def setUp(self):
        srv = make_server(Store(), "tok", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{srv.server_address[1]}"
        srv.origin = self.url

    def call(self, body=None, token="tok", origin=True):
        headers = {"Content-Type": "application/json", **({"X-Room-Token": token} if token else {}), **({"Origin": self.url} if origin else {})}
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + "/api/logins", headers=headers, data=data, method="GET" if body is None else "POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def test_get_needs_the_token_and_returns_the_rows(self):
        rows = [{"service": "claude", "label": "Claude subscription", "state": "unknown", "account": "", "why": "x"}]
        with mock.patch.object(logins, "probe_all", return_value=rows):
            self.assertEqual(self.call(token=None)[0], 403)
            self.assertEqual(self.call(), (200, {"logins": rows}))

    def test_post_launches_one_listed_service_and_says_only_launched(self):
        with mock.patch.object(logins, "launch") as launch:
            self.assertEqual(self.call({"service": "github"}), (200, {"launched": "github"}))
        launch.assert_called_once_with("github")

    def test_post_refuses_by_name_and_launches_nothing(self):
        with mock.patch.object(logins, "launch") as launch:
            for body in ({"service": "aws"}, {"service": ["github"]}, {"service": "github", "args": ["--show-token"]}, {}, {"name": "github"}, ["github"]):
                with self.subTest(body=body):
                    code, out = self.call(body)
                    self.assertEqual(code, 400)
                    self.assertIn("/api/logins takes exactly {service:", json.dumps(out))
            self.assertEqual(self.call({"service": "github"}, origin=False)[0], 403)
            self.assertEqual(self.call({"service": "github"}, token="wrong")[0], 403)
        launch.assert_not_called()

    def test_a_launch_that_cannot_open_is_a_400_with_our_words(self):
        with mock.patch.object(logins, "launch", side_effect=logins.LoginError("GitHub is not installed on this machine")):
            code, out = self.call({"service": "github"})
        self.assertEqual(code, 400)
        self.assertIn("not installed", json.dumps(out))


if __name__ == "__main__":
    unittest.main()
