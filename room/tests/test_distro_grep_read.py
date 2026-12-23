"""P49-42: `git --no-pager -C <the distro repo> grep <literals> <ref> -- <repo-relative paths>` is ONE read the rules lift (rules._distro_grep_operands):
the -C lies outside the project, the operands resolve against the workspace and hit its config names, and a seat's rote ask went to @OC every time.
The grammar is private to that form: no other verb, no -c, no pager, one ref, no path outside the distro repo. The operands still get the secret
judgment under -C through _lifted_where.

    python -m unittest room.tests.test_distro_grep_read
"""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, resolve, rules, worktrees

ROLES = {"eng": ("ENG",), "oc": ("OC",), "qc": ("QCA",), "desk": ("DESK",), "val": ("VAL",), "rev": ("REV",)}
EMPTY = 'profile = "present"\nhold_s = 120\n'


def junction(target, link):
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
        return True
    except (ImportError, OSError):
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except OSError:
            return False


class DistroGrep(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))
        self.proj, self.dist, self.other = self.tmp / "proj", self.tmp / "dist", self.tmp / "other"
        for repo in (self.proj, self.dist, self.other):
            (repo / ".git").mkdir(parents=True)
            (repo / "room").mkdir()
        self.d, self.p, self.o = (x.as_posix() for x in (self.dist, self.proj, self.other))
        for obj, name, value in ((config, "PROJECT_DIR", self.proj), (config, "REPO", self.proj), (config, "SOURCE_ROOT", self.proj),
                                 (worktrees, "DISTRO_REPO", self.d), (resolve, "PROJECTS_ROOT", str(self.tmp))):
            patch = mock.patch.object(obj, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        toml = self.tmp / "rules.toml"
        toml.write_text(EMPTY, encoding="utf-8")
        self.r = rules.Rules(toml, roles_of=lambda c: ROLES.get(c, ()))

    def cmd(self, tail, where=None, head="git --no-pager"):
        return f"{head} -C {where or self.d} grep {tail}"

    def lift(self, command):
        return rules._distro_grep_operands(command)

    def judge(self, command, chair="eng", tool="Bash"):
        return self.r.evaluate(tool, {"command": command}, str(self.proj), str(self.proj), chair=chair)

    # ---- the form ----------------------------------------------------------------------------------------------------
    POSITIVE = (
        'git --no-pager -C {d} grep -n -E "_decorrelated|review_mode|base_of" d-p49-8b -- room/seatreg.py room/spawn.py room/models.py',
        "git --no-pager -C {d} grep -n -e '_root_parts' -e 'C:/TSaR' -e 'C:\\TSaR' 6be15fd1 -- room/rules.py room/rules.toml",
        "git --no-pager -C {d} grep -n -e '@ROOT' -e 'C:/TSaR' 6be15fd1 -- room/rules.toml room/init.py",
        'git.exe --no-pager -C {d} grep -A3 -B2 -i "dev_room" d-s13 -- agents.md room/config.py',
        "git --no-pager -C {d} grep -nF 'review_mode' main -- room/roles.toml",
    )

    def test_the_recorded_forms_pass_for_every_role_in_both_shells(self):
        for template in self.POSITIVE:
            command = template.format(d=self.d)
            self.assertIsNotNone(self.lift(command), command)
            for chair in ROLES:
                for tool in ("Bash", "PowerShell"):
                    with self.subTest(chair=chair, tool=tool, command=command[:70]):
                        v = self.judge(command, chair, tool)
                        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("allow", "default", "default"), v)

    def test_the_baseline_without_the_lift_does_not_allow_a_config_operand(self):
        """Red control: with the form unrecognised, the same calls reach the workspace's config names and are not allowed."""
        with mock.patch.object(rules, "_distro_grep_operands", return_value=None):
            for template in self.POSITIVE[:3]:
                command = template.format(d=self.d)
                for chair in ROLES:
                    with self.subTest(chair=chair, command=command[:70]):
                        self.assertNotEqual(self.judge(command, chair)["disposition"], "allow")

    def test_the_operands_are_the_paths_alone_and_the_dir_as_written(self):
        self.assertEqual(self.lift(self.POSITIVE[0].format(d=self.d)),
                         ({"room/seatreg.py", "room/spawn.py", "room/models.py"}, self.d))
        self.assertEqual(self.lift(self.POSITIVE[2].format(d=self.d))[0], {"room/rules.toml", "room/init.py"})

    # ---- the text ----------------------------------------------------------------------------------------------------
    def test_a_changed_or_extended_call_is_refused(self):
        good = self.POSITIVE[0].format(d=self.d)
        for command in (good.replace("--no-pager ", ""), good.replace("git --no-pager", "git"), good.replace("git --no-pager", "git -c core.pager=x --no-pager"),
                        good.replace("-C " + self.d, "-C " + self.d + " -c core.pager=x"), good.replace("grep -n", "-c a=b grep -n"),
                        good + "; echo x", "echo x; " + good, good + " && echo x", good + " | head", good + " > out.txt", good + "\nls",
                        good.replace(" -- ", " "), good.replace("grep", "show"), good.replace("grep", "log --oneline"),
                        good.replace("grep", "diff --stat"), good.replace("grep", "ls-files"), good.replace("grep -n -E", "grep --no-index -n -E"),
                        good.replace("grep -n", "grep --untracked -n"), good.replace("grep -n", "grep -O -n"),
                        good.replace("grep -n", "grep --open-files-in-pager -n"), good.replace("grep -n", "grep -r -n"),
                        good.replace(" -- ", "  --  "), good.replace("--no-pager -C", "--no-pager  -C"), good.replace("git ", "git  "), ""):
            with self.subTest(command=command[:90]):
                self.assertIsNone(self.lift(command))
                if command:
                    # Not lifted means the verdict is whatever the call had without this form. Run 3c8f1a62 showed `...room/models.py; echo x`
                    # judged allow: the resolver reads the glued word `models.py;` as no config path, with or without the lift.
                    with mock.patch.object(rules, "_distro_grep_operands", return_value=None):
                        base = self.judge(command)
                    self.assertEqual(self.judge(command), base, command)

    def test_the_patterns_are_quoted_literals_only(self):
        for tail in ('$x d-s13 -- room/a.py', '"$x" d-s13 -- room/a.py', '"`x`" d-s13 -- room/a.py', '"a;b" d-s13 -- room/a.py',
                     '"a"b d-s13 -- room/a.py', '"-e" d-s13 -- room/a.py', "'-x' d-s13 -- room/a.py", 'abc d-s13 -- room/a.py',
                     '"a" "b" d-s13 -- room/a.py', '-e "a" "b" d-s13 -- room/a.py', '-e d-s13 -- room/a.py', '"" d-s13 -- room/a.py',
                     '"a{1}" d-s13 -- room/a.py', '"a*" d-s13 -- room/a.py', '"a(b)" d-s13 -- room/a.py', "'a\"b' d-s13 -- room/a.py",
                     '"a&b" d-s13 -- room/a.py', '"a>b" d-s13 -- room/a.py', '"a!b" d-s13 -- room/a.py', '"a%b%" d-s13 -- room/a.py'):
            with self.subTest(tail=tail):
                self.assertIsNone(self.lift(self.cmd(tail)))
        self.assertIsNotNone(self.lift(self.cmd('"a b" d-s13 -- room/a.py')))

    def test_a_double_quoted_literal_never_ends_in_a_backslash(self):
        """revw3 1213974: Bash reads `\\"` as an escaped quote, so the repeated-pattern text below is ONE string to Bash (its `|` unquoted) while
        the tokenizer and a naive regex see two clean literals. Probe: _scratch/engi9/probe_dq_boundary.py (the accepted form before the fix)."""
        hold = self.cmd('-e "a\\" -e "x|echo p\\" main -- room/rules.py')
        self.assertEqual(hold, 'git --no-pager -C ' + self.d + ' grep -e "a\\" -e "x|echo p\\" main -- room/rules.py')
        for command in (hold, self.cmd('"a\\" main -- room/a.py'), self.cmd('"\\" main -- room/a.py'), self.cmd('-n -e "a b\\" main -- room/a.py'),
                        self.cmd('"a\\\\" main -- room/a.py')):
            with self.subTest(command=command):
                self.assertIsNone(self.lift(command))
        v = self.judge(hold)                      # room/rules.py is a live config name, so the unlifted call asks
        self.assertNotEqual(v["disposition"], "allow", v)
        for tail in ('"C:\\TSaR" main -- room/a.py', "'a\\' main -- room/a.py", "-e 'C:\\TSaR' -e \"a|b\" main -- room/a.py", '"a\\b" main -- room/a.py',
                     "-e 'a\\' -e 'x|b' main -- room/a.py"):
            with self.subTest(tail=tail):
                self.assertIsNotNone(self.lift(self.cmd(tail)))

    def test_exactly_one_plain_ref_is_required(self):
        for ref in ("", "a..b", "HEAD^", "HEAD~2", "HEAD:room/a.py", "-x", "main/", "x.lock", "x.", "@{u}", "a//b", "a b", ".hidden", "/abs",
                    "C:x", "x" * 61, "--", "$x", "`x`"):
            with self.subTest(ref=ref):
                self.assertIsNone(self.lift(self.cmd(f'"a" {ref} -- room/a.py')))
        self.assertIsNone(self.lift(self.cmd('"a" -- room/a.py')))                       # the working tree: no fallback
        self.assertIsNone(self.lift(self.cmd('"a" main d-s13 -- room/a.py')))            # two refs
        for ref in ("main", "d-p49-8b", "6be15fd1", "feature/x.y", "v1.2", "0" * 40, "x" * 60):
            with self.subTest(ref=ref):
                self.assertIsNotNone(self.lift(self.cmd(f'"a" {ref} -- room/a.py')))

    def test_a_ref_that_equals_a_path_is_refused_so_no_path_leaves_judgment(self):
        for tail in ('"a" room -- room', '"a" main -- main room/a.py', '"a" abc1234 -- room/a.py abc1234'):
            with self.subTest(tail=tail):
                self.assertIsNone(self.lift(self.cmd(tail)))
        self.assertIsNotNone(self.lift(self.cmd('"a" room -- room/a.py')))              # a ref that merely prefixes a path is no collision

    def test_a_ref_named_for_a_config_glob_is_not_allowed(self):
        """The ref is a word the resolver reads as a workspace path: agents.md is an explicit config glob, so it still asks."""
        command = self.cmd('"a" agents.md -- room/a.py')
        self.assertIsNotNone(self.lift(command))
        self.assertNotEqual(self.judge(command)["disposition"], "allow")

    def test_the_paths_are_plain_repo_relative_names(self):
        for path in ("../a", "room/../a", "..", ".", "./a", "room/./a", ".git/config", "room/.git/x", ".GIT/config", "room/", "/abs/a", "C:/x/a", "C:a",
                     "room/*.py", "room/[a].py", "room/{a,b}", ":(top)a", "-x", ":a", "a:b", "a\\b", "~/a", "$x", "a;b", "a$b", "a,b", "a'b"):
            with self.subTest(path=path):
                self.assertIsNone(self.lift(self.cmd(f'"a" main -- {path}')))
        self.assertIsNone(self.lift(self.cmd('"a" main --')))
        self.assertIsNotNone(self.lift(self.cmd('"a" main -- room/a.py .gitignore a_b-c.d/e')))

    # ---- the repo ----------------------------------------------------------------------------------------------------
    def test_only_the_canonical_distro_root_is_the_dir(self):
        good = '"a" main -- room/a.py'
        for where in (self.p, self.o, self.d + "/room", self.d + "/..", self.d + "/../dist", "C:/projects/distro/TSaR", "dist", ".", "..",
                      self.d.replace("/", "\\"), "'" + self.d + "'", "$D", "~", self.d + "x"):
            with self.subTest(where=where):
                self.assertIsNone(self.lift(self.cmd(good, where)))
                self.assertNotEqual(self.judge(self.cmd(good + " room/rules.toml", where))["disposition"], "allow")
        self.assertIsNotNone(self.lift(self.cmd(good, self.d + "/")))

    def test_a_distro_root_without_a_git_dir_or_behind_a_link_is_refused(self):
        good = '"a" main -- room/a.py'
        (self.dist / ".git").rmdir()
        self.assertIsNone(self.lift(self.cmd(good)))
        (self.dist / ".git").mkdir()
        self.assertIsNotNone(self.lift(self.cmd(good)))
        link = self.tmp / "dlink"
        if not junction(self.dist, link):
            self.skipTest("this box cannot make a junction or symlink")
        self.assertIsNone(self.lift(self.cmd(good, link.as_posix())))
        with mock.patch.object(worktrees, "DISTRO_REPO", link.as_posix()):
            self.assertIsNone(self.lift(self.cmd(good, link.as_posix())))

    def test_no_distro_repo_configured_lifts_nothing(self):
        with mock.patch.object(worktrees, "DISTRO_REPO", (self.tmp / "none").as_posix()):
            self.assertIsNone(self.lift(self.cmd('"a" main -- room/a.py')))

    # ---- the secret judgment under -C --------------------------------------------------------------------------------
    def test_the_operands_are_judged_under_the_distro_root_and_a_secret_is_denied(self):
        for secret in ("room.token", "room.x.token", ".claude/.credentials.json", ".codex/auth.json", ".claude.json"):
            command = self.cmd(f'"a" main -- room/a.py {secret}')
            with self.subTest(secret=secret):
                self.assertIsNotNone(self.lift(command))
                under = rules._lifted_where("Bash", {"command": command}, str(self.proj))
                self.assertIsNotNone(rules._secret_hit("Bash", under), under)          # the glob secret check, on the path as read under -C
                for chair in ROLES:
                    v = self.judge(command, chair)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"), (chair, v))
        plain = rules._lifted_where("Bash", {"command": self.cmd('"a" main -- room/a.py')}, str(self.proj))
        self.assertIsNone(rules._secret_hit("Bash", plain), plain)

    def test_a_secret_word_in_the_pattern_or_a_key_store_path_is_still_denied(self):
        for command in (self.cmd('"chair_tokens" main -- room/a.py'), self.cmd('"a" main -- state/x.py'), self.cmd('"a" main -- chairs/x.py')):
            with self.subTest(command=command):
                self.assertEqual(self.judge(command)["disposition"], "deny")

    # ---- what still wins ---------------------------------------------------------------------------------------------
    def test_a_builtin_verdict_is_kept(self):
        held = {"class": "config surface", "disposition": "escalate", "why": "w", "rule": "builtin", "to": None}
        with mock.patch.object(rules, "builtin", return_value=held):
            self.assertEqual(self.judge(self.POSITIVE[0].format(d=self.d)), held)

    def test_the_project_own_grep_forms_are_unchanged(self):
        """No shared grammar moved: a project -C grep keeps the old hex-only commit, a branch word there is still not lifted."""
        hexed = f'git --no-pager -C {self.p} grep -n "a" 6be15fd1 -- room/a.py'
        branch = f'git --no-pager -C {self.p} grep -n "a" d-p49-8b -- room/a.py'
        self.assertIsNone(self.lift(hexed))
        self.assertIsNotNone(rules._git_read_operands(hexed))
        self.assertIsNone(rules._git_read_operands(branch))
        self.assertEqual(rules._git_read_operands(self.POSITIVE[2].format(d=self.d)), ({"room/rules.toml", "room/init.py"}, self.d))


if __name__ == "__main__":
    unittest.main()
