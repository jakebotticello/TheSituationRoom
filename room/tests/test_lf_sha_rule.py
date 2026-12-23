"""P23-276: the Desk's `python -I <project>/tools/lf_sha.py <abs file>+` hash read passes without an OC ask, over a config surface
too, and everything near it is refused exactly as before. The bare `python <script>` form asks again (qc_a4 f-r F1, orch 1443438).

rules.LF_SHA_PIN names the helper's bytes and this file holds the text the pin names: a rewrite of the helper is a rules.py landing
(orch 1441890, revw3 1441842). The helper moved from the gitignored _scratch to tools/ (P57-8, orch 1704126); the old place is no helper.
"""
import hashlib
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from room import config, rules
from room.tests.test_roles import Frozen

HELPER = '''"""Each path's LF-normalised sha256[:16], for a Desk packet.

    python -I C:/projects/sample/tsar/tools/lf_sha.py PATH...
"""
import hashlib
import pathlib
import sys

for arg in sys.argv[1:]:
    data = pathlib.Path(arg).read_bytes().replace(b"\\r\\n", b"\\n")
    print(hashlib.sha256(data).hexdigest()[:16], arg)
'''
SECRET = "C:/projects/sample/tsar-room/state/room.token"


class DeskLfSha(Frozen):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = pathlib.Path(folder.name)
        (self.repo / "room").mkdir()
        (self.repo / "tools").mkdir()
        for name in ("room/rules.py", "room/rules.toml", "untracked.txt"):
            (self.repo / name).write_text("fixture", encoding="utf-8")
        (self.repo / "tools" / "lf_sha.py").write_bytes(HELPER.encode())
        for name in ("REPO", "PROJECT_DIR"):
            patcher = mock.patch.object(config, name, self.repo)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.held = ("DESK",)
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: ())
        self.script = (self.repo / "tools" / "lf_sha.py").as_posix()
        self.rules_py = (self.repo / "room" / "rules.py").as_posix()
        self.toml = (self.repo / "room" / "rules.toml").as_posix()
        self.plain = (self.repo / "untracked.txt").as_posix()

    def lift(self, command):
        return rules._git_read_operands(command, held=self.held, cwd=str(self.repo))

    def ev(self, command, tool="PowerShell"):
        return self.policy.evaluate(tool, {"command": command}, str(self.repo), str(self.repo), chair="reader")

    def call(self, *operands, script=None, py="python", flags="-I"):
        return " ".join([py, *flags.split(), script or self.script, *operands])

    def test_the_pin_names_the_helper_text_held_here(self):
        self.assertEqual(hashlib.sha256(HELPER.encode()).hexdigest(), rules.LF_SHA_PIN)

    def test_the_desk_hashes_named_files_in_both_shells_config_surfaces_included(self):
        valid = [self.call(self.rules_py), self.call(self.toml, self.plain), self.call(self.plain, self.rules_py, self.toml),
                 self.call(self.rules_py, py="python.exe"), self.call(self.rules_py, py="Python")]
        for held in (("DESK",), ("DESK", "ENG"), ("OC", "DESK")):
            self.held = held
            for command in valid:
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(held=held, command=command, tool=tool):
                        self.assertEqual(self.lift(command), (set(command.split()[3:]), None))
                        self.assertEqual(self.ev(command, tool)["disposition"], "allow")

    def test_a_crlf_helper_with_the_same_text_is_the_pinned_helper(self):
        (self.repo / "tools" / "lf_sha.py").write_bytes(HELPER.replace("\n", "\r\n").encode())
        self.assertIsNotNone(self.lift(self.call(self.rules_py)))

    def test_every_other_role_keeps_its_verdict(self):
        command = self.call(self.rules_py)
        for held in ((), ("ENG",), ("OC",), ("REV",), ("QCA",), ("VAL",)):
            self.held = held
            for tool in ("PowerShell", "Bash"):
                with self.subTest(held=held, tool=tool):
                    self.assertIsNone(self.lift(command))
                    self.assertEqual(self.ev(command, tool)["disposition"], "deny" if held == ("OC",) else "escalate")    # OC never reads a config surface by shell

    def test_a_missing_or_changed_helper_keeps_the_old_verdict(self):
        command = self.call(self.rules_py)
        script = self.repo / "tools" / "lf_sha.py"
        for body in (HELPER + " ", HELPER.replace("[:16]", "[:32]"), HELPER.replace("\n", "\r"), b"", b"x" * 5000):
            script.write_bytes(body if isinstance(body, bytes) else body.encode())
            with self.subTest(body=body[:20]):
                self.assertIsNone(self.lift(command))
                self.assertEqual(self.ev(command)["disposition"], "escalate")
        script.unlink()
        self.assertIsNone(self.lift(command))
        self.assertEqual(self.ev(command)["disposition"], "escalate")

    def test_a_helper_reached_through_a_junction_is_not_the_helper_by_either_name(self):
        """revw3 1442547: with tools a junction to a folder holding the pinned text, the destination's own path resolves to the
        same file the fixed path does, so only a link check on the fixed path itself refuses it. A directory junction: no dev mode."""
        (self.repo / "tools" / "lf_sha.py").unlink()
        (self.repo / "tools").rmdir()
        real = self.repo / "real_tools"
        real.mkdir()
        (real / "lf_sha.py").write_bytes(HELPER.encode())
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.repo / "tools"), str(real)], capture_output=True, check=False)
        if made.returncode:
            self.skipTest("cannot make a directory junction here")
        self.addCleanup(lambda: (self.repo / "tools").rmdir())
        for name in (f"{real.as_posix()}/lf_sha.py", self.script):
            with self.subTest(named=name):
                self.assertIsNone(self.lift(self.call(self.rules_py, script=name)))
        self.assertEqual(self.ev(self.call(self.rules_py, script=f"{real.as_posix()}/lf_sha.py"))["disposition"], "escalate")

    def test_the_bare_form_without_isolation_asks_again_for_the_desk_in_both_shells(self):
        for held in (("DESK",), ("DESK", "ENG")):
            self.held = held
            for tool in ("PowerShell", "Bash"):
                with self.subTest(held=held, tool=tool):
                    bare = self.call(self.rules_py, flags="")
                    self.assertIsNone(self.lift(bare))
                    self.assertEqual(self.ev(bare, tool)["disposition"], "escalate")

    def test_a_planted_sibling_module_runs_without_isolation_and_never_under_the_lifted_form(self):
        """qc_a4 f-r F1: python puts the script's own folder first on sys.path, so a planted tools/hashlib.py would run under the
        Desk's unasked call. The control proves the plant is live; the lifted `-I` form hashes the operand and never imports it."""
        marker = self.repo / "planted.txt"
        (self.repo / "tools" / "hashlib.py").write_text(f"import pathlib\npathlib.Path({marker.as_posix()!r}).write_text('ran')\n", encoding="utf-8")
        script, operand = self.script, self.plain
        subprocess.run([sys.executable, script, operand], capture_output=True, check=False, cwd=self.repo)
        self.assertTrue(marker.exists(), "control: the plant must be live when python runs the script without -I")
        marker.unlink()
        done = subprocess.run([sys.executable, "-I", script, operand], capture_output=True, text=True, check=False, cwd=self.repo,
                              env={**os.environ, "PYTHONPATH": str(self.repo / "tools")})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertRegex(done.stdout, r"^[0-9a-f]{16} ")
        self.assertFalse(marker.exists(), "the isolated run imported the planted module")
        self.assertIsNotNone(self.lift(self.call(operand)))      # and the policy lifts exactly that isolated form

    def test_another_script_or_interpreter_or_flag_is_not_the_helper(self):
        other = self.repo / "tools" / "copy.py"
        other.write_bytes(HELPER.encode())
        elsewhere = self.repo / "room" / "lf_sha.py"
        elsewhere.write_bytes(HELPER.encode())
        old_place = self.repo / "_scratch" / "lf_sha.py"            # P57-8: the pinned bytes in the OLD place are no helper
        old_place.parent.mkdir()
        old_place.write_bytes(HELPER.encode())
        bad = [self.call(self.rules_py, script=other.as_posix()), self.call(self.rules_py, script=elsewhere.as_posix()),
               self.call(self.rules_py, script=old_place.as_posix()),
               self.call(self.rules_py, script="tools/lf_sha.py"), self.call(self.rules_py, script="./tools/lf_sha.py"),
               self.call(self.rules_py, py="python3"), self.call(self.rules_py, py="py"), self.call(self.rules_py, py="C:/Python/python.exe"),
               f"python -u {self.script} {self.rules_py}", f"python -c {self.script} {self.rules_py}", f"python {self.script}",
               f"python -I {self.script}", f"python -i {self.script} {self.rules_py}", f"python -I -u {self.script} {self.rules_py}",
               f"python -Iu {self.script} {self.rules_py}", f"python -I -I {self.script} {self.rules_py}", f"python -E -I {self.script} {self.rules_py}",
               f"python -I -c {self.script} {self.rules_py}", f"python -I -m {self.script} {self.rules_py}", f"python -I -B {self.script} {self.rules_py}",
               f"python {self.script} -I {self.rules_py}", f"python -- {self.script} {self.rules_py}", f"python -I -- {self.script} {self.rules_py}",
               f"python {self.script} -x {self.rules_py}", f"python {self.script} --help {self.rules_py}", f"python {self.script} {self.script} -",
               f"python {self.script} {self.rules_py} {self.script.replace('lf_sha', 'lf_sha2')}"]
        for command in bad:
            with self.subTest(command=command):
                self.assertIsNone(self.lift(command))
        for tool in ("PowerShell", "Bash"):
            self.assertEqual(self.ev(self.call(self.rules_py, script=other.as_posix()), tool)["disposition"], "escalate")

    def test_an_operand_that_is_not_one_plain_absolute_file_in_the_repo_refuses_the_whole_call(self):
        outside = pathlib.Path(tempfile.gettempdir(), "lf_sha_outside.txt")
        bad = ["room/rules.py", "./room/rules.py", "-x", f"{self.rules_py}:stream", f"{self.repo.as_posix()}/room/../room/rules.py",
               f"{self.repo.as_posix()}/room/*.py", f"{self.repo.as_posix()}/room/[r]ules.py", f"'{self.rules_py}'", f'"{self.rules_py}"',
               self.rules_py.replace("/", "\\"), self.repo.as_posix(), f"{self.repo.as_posix()}/room", f"{self.repo.as_posix()}/missing.txt",
               f"{self.repo.as_posix()}/.git/config", "$x", f"$env:TEMP/{self.rules_py}", "~/x", "@x", f"{self.rules_py},{self.plain}",
               "//./C:/Windows/win.ini", "//server/share/x", "//?/C:/Windows/win.ini", "C:x", "/x", outside.as_posix(), SECRET]
        for operand in bad:
            for command in (self.call(operand), self.call(self.rules_py, operand), self.call(operand, self.rules_py)):
                with self.subTest(command=command):
                    self.assertIsNone(self.lift(command))
        for tool in ("PowerShell", "Bash"):
            self.assertEqual(self.ev(self.call(self.rules_py, "room/rules.py"), tool)["disposition"], "escalate")

    def test_a_chain_redirect_pipe_or_substitution_is_not_the_helper(self):
        call = self.call(self.rules_py)
        bad = [f"{call} ; echo x", f"{call} && echo x", f"{call} | cat", f"{call} > out.txt", f"{call} 2>&1", f"{call} $(echo x)",
               f"{call} `echo x`", f"X=1 {call}", f"{call}\n{call}", f"{call}\r", f"{call}\t\v", f"{call}&echo x", f"{call};echo x",
               f"{call} || echo x", f"{call} # x", f"cmd /c {call}", f"& {call}", f"({call})", f"{self.call(self.rules_py)} {self.plain};{self.plain}"]
        for command in bad:
            with self.subTest(command=command):
                self.assertIsNone(self.lift(command))
        for tool in ("PowerShell", "Bash"):
            self.assertNotEqual(self.ev(f"{call} ; echo x", tool)["disposition"], "allow")

    def test_a_secret_operand_still_denies(self):
        for tool in ("PowerShell", "Bash"):
            verdict = self.ev(self.call(SECRET), tool)
            self.assertNotEqual(verdict["disposition"], "allow")
            verdict = self.ev(self.call(self.rules_py, SECRET), tool)
            self.assertNotEqual(verdict["disposition"], "allow")


if __name__ == "__main__":
    unittest.main()
