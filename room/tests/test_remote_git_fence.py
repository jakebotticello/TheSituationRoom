"""P57-6 D2 (orch 1706550, revw 1706535 and 1706592): a shell git that reaches a remote is denied for every role in both shells,
because that SSH goes through the owner's 1Password agent and prompts him. In-process on the shipped rules.toml: no subprocess, no network.

    python -m unittest room.tests.test_remote_git_fence

fetch and pull deny whatever the operand; ls-remote and clone keep one exit (a local-path first operand, and a clone without
submodule recursion); remote update, remote show <name>, submodule update and submodule add deny; push keeps its own class.
"""
import unittest

from room import config, rules

ROOT = config.PROJECT_DIR.as_posix()
ROLES = {"eng": ("ENG",), "desk": ("DESK",), "oc": ("OC",), "qca": ("QC",), "none": ()}
SHELLS = ("Bash", "PowerShell")
CLASS = "git remote"

DENIED = (
    # fetch: every operand, local paths and recursion switches included
    "git fetch", "git fetch origin", "git fetch --all", "git fetch origin main", f"git -C {ROOT} fetch origin",
    "git --no-pager fetch origin", "git.exe fetch origin", "git -c core.pager=cat fetch origin", '"git" fetch origin',
    "GIT FETCH origin", "git fetch --dry-run", "git fetch git@github.com:o/r.git", "git fetch https://github.com/o/r.git",
    "git fetch C:/x/y.bundle", "git fetch ./other", "git fetch --no-recurse-submodules C:/x/y.bundle",
    f"git -C {ROOT}/_scratch/wt/w fetch {ROOT}", "GIT_TERMINAL_PROMPT=0 git fetch origin",
    # pull
    "git pull", "git pull origin main", f"git -C {ROOT} pull --ff-only", "git pull C:/x/src",
    # ls-remote: a remote name, no operand, a URL
    "git ls-remote", "git ls-remote origin", "git ls-remote origin refs/heads/main", f"git -C {ROOT} ls-remote origin refs/heads/main",
    "git ls-remote --heads origin", "git ls-remote --heads", "git ls-remote git@github.com:o/r.git",
    "git ls-remote https://github.com/o/r.git",
    # clone: a URL, a remote name, or a local path with submodule recursion
    "git clone git@github.com:o/r.git x", "git clone https://github.com/o/r.git", "git clone origin",
    "git clone C:/x/src dst --recurse-submodules", "git clone --recursive C:/x/src dst", "git clone C:/x/src dst --recurse-submodules=.",
    # remote, submodule
    "git remote update", "git remote show origin", "git remote -v show origin", "git remote show -n origin",
    "git submodule update", "git submodule update --init", "git submodule update --remote", "git submodule update --init --recursive",
    "git submodule add git@github.com:o/r.git sub", "git submodule add C:/x/src sub",
    # chains, pipes, redirects
    f"git -C {ROOT} status; git -C {ROOT} fetch origin", "git status && git fetch origin", f"git -C {ROOT} fetch origin | cat",
    "git fetch C:/x/y.bundle; git status",
)
SHELL_ONLY = {"PowerShell": ("& git fetch origin", "git fetch origin 2>&1", "Invoke-Expression 'git fetch origin'")}

# Not this rule's: a local-path ls-remote or clone, and the local reads that must stay as they were.
STAYS = (
    "git ls-remote C:/x/y.git", f"git ls-remote {ROOT}/_scratch/x.git refs/heads/main", "git ls-remote --heads ./other",
    "git clone C:/x/src dst", "git clone --depth=1 ./src dst", f"git clone {ROOT}/_scratch/src {ROOT}/_scratch/dst",
    "git remote", "git remote -v", "git remote show", "git remote get-url origin", "git remote add x C:/y",
    "git status", "git log --oneline -3", "git log --grep=fetch", "git diff --stat", "git rev-parse HEAD", "git branch",
    "git stash push -m pull", "git commit -m fetch -- a.txt",
)
PLAIN_ALLOW = ("git status", "git log --oneline -3", "git diff --stat", "git rev-parse HEAD", "git remote -v")


class RemoteGitFence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = {role: rules.Rules(config.RULES, roles_of=lambda c, h=held: h, permissions_of=lambda c: ())
                      for role, held in ROLES.items()}
        cls.where = str(config.PROJECT_DIR)

    def verdict(self, role, tool, command):
        return self.policy[role].evaluate(tool, {"command": command}, self.where, self.where, chair=role)

    def test_every_remote_reaching_form_is_denied_for_every_role_in_both_shells(self):
        for role in ROLES:
            for tool in SHELLS:
                for command in DENIED + SHELL_ONLY.get(tool, ()):
                    with self.subTest(role=role, tool=tool, command=command):
                        got = self.verdict(role, tool, command)
                        self.assertEqual((got["disposition"], got["class"]), ("deny", CLASS), got)

    def test_the_denial_names_the_cause_and_does_not_offer_the_broker_as_a_fetch(self):
        why = self.verdict("eng", "Bash", "git fetch origin")["why"]
        self.assertIn("1Password", why)
        self.assertIn("pushes only", why)
        self.assertIn("no fetch or pull", why)

    def test_a_local_path_ls_remote_or_clone_and_the_local_reads_are_not_this_rules(self):
        for role in ROLES:
            for tool in SHELLS:
                for command in STAYS:
                    with self.subTest(role=role, tool=tool, command=command):
                        self.assertNotEqual(self.verdict(role, tool, command)["class"], CLASS, command)

    def test_the_plain_local_reads_still_allow(self):
        for role in ROLES:
            for tool in SHELLS:
                for command in PLAIN_ALLOW:
                    with self.subTest(role=role, tool=tool, command=command):
                        self.assertEqual(self.verdict(role, tool, command)["disposition"], "allow")

    def test_a_shell_push_keeps_its_own_class(self):
        for role in ROLES:
            for tool in SHELLS:
                with self.subTest(role=role, tool=tool):
                    got = self.verdict(role, tool, "git push origin main")
                    self.assertEqual((got["disposition"], got["class"]), ("deny", "git push"), got)

    def test_the_rule_is_one_row(self):
        rows = rules.parse(config.RULES.read_text(encoding="utf-8"))["rules"]
        self.assertEqual(len([r for r in rows if r["class"] == CLASS]), 1)


if __name__ == "__main__":
    unittest.main()
