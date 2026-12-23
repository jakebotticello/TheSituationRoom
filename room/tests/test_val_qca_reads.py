"""The read-only calls VAL and QCA make over other chairs' worktrees (orch#493, orch#483; orch ruling option A, room:1410704).

Every FLAT form below, with literal absolute paths and no shell variable, is allowed by default for a VAL or QCA chair; no rule
names it. What asks "cannot be located; asking @OC" is a LOOP variable or a variable standing as the command word (`for f in ..; do ..$f..`,
`Q=..; $Q/ruff.exe`), because the resolver cannot read them. So VAL and QCA type the flat form and nothing is widened. This module pins both halves and
the fences that stay: a secret path, a config surface, a delete in a chain and a shell write outside the tree.

LIMITS: each row judges one call at a time through Rules.evaluate on the frozen test config, with no worktree bound and an
empty temp workspace. It is not a run of the live approval path, says nothing about a Codex chair, and does not exercise
the tools' own write flags: ruff's `--fix` and `--output-file` are allowed by default today (oc#267; deferred by orch, note
1410693) and are NOT pinned here as correct.

    python -m unittest room.tests.test_val_qca_reads
"""
import pathlib
import tempfile

from room import config, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

REPO = "C:/projects/sample/tsar"


def setUpModule():
    rootfix.pin(REPO, tree=True)        # rules.toml's @ROOT@ and the project's QC ruff (rules._is_qc_ruff) are under this literal root here (P49-10)


WT = f"{REPO}/_scratch/wt/engi-p23-261"
Q = f"{REPO}/_scratch/qc/.venv/Scripts"
SEL = "F401,F841,ARG,C901"
TEXT = """
[chairs.vali4]
vendor = "claude"
roles = ["VAL"]

[chairs.qc_a4]
vendor = "claude"
roles = ["QCA"]
"""
FLAT_ALLOWED = [
    f"python {REPO}/tools/lf_sha.py {WT}/room/guests.py {WT}/room/memsize.py",
    f"git -C {WT} rev-parse --short HEAD",
    f"git -C {WT} status --short",
    f"git -C {WT} status --short | tr '\\n' ' '",
    f"git -C {WT} rev-parse --short HEAD && git -C {WT} status --short",
    f"cd {WT} && git rev-parse --short HEAD",
    'python -c "import secrets;print(secrets.token_hex(16))"',
    f"tr -d '\\r' < {WT}/room/guests.py | sha256sum | cut -c1-16",
    f"ls {WT}/room | wc -l",
    f"{Q}/ruff.exe check --no-fix --no-cache --isolated --select {SEL} --output-format concise {WT}/room/guests.py",
    f"{Q}/ruff.exe check --no-fix --no-cache --isolated --select {SEL} {WT}/room/guests.py {WT}/room/memsize.py | tail -20",
    f"{Q}/complexipy.exe --max-complexity-allowed 15 --plain {WT}/room/guests.py",
    f"git -C {WT} show --no-textconv --no-ext-diff f117c2bc:room/guests.py | {Q}/ruff.exe check --no-fix --no-cache --isolated --stdin-filename room/guests.py -",
]
# The forms the two seats used to type, which the resolver cannot read, so each still asks @OC: a loop variable, and a variable
# standing where the command word is. (A variable in an OPERAND, like `W=..; git -C $W status`, does resolve: measured, not pinned.)
VARIABLE_FORMS = [
    f"for f in room/guests.py room/memsize.py; do tr -d '\\r' < {WT}/$f | sha256sum | cut -c1-8; done | tr '\\n' ' '",
    f"Q={Q}; $Q/ruff.exe check --no-fix {WT}/room/guests.py",
]
# What stays fenced for these two roles: command -> (disposition, class).
FENCED = {
    f"python {REPO}/tools/lf_sha.py C:/projects/sample/tsar-room/state/room.db":("deny", "secret"),
    f"tr -d '\\r' < C:/projects/sample/tsar-room/state/x | sha256sum | cut -c1-16": ("deny", "secret"),
    f"{Q}/ruff.exe check --no-fix C:/projects/sample/tsar-room/state/x.py": ("deny", "secret"),
    f"python {REPO}/tools/lf_sha.py {REPO}/room/rules.toml":("escalate", "config surface"),     # the LIVE config; a wt copy is not (oc#267)
    f"git -C {WT} rev-parse --short HEAD; rm -f {WT}/x": ("deny", "delete"),
    f"{Q}/ruff.exe check {WT}/room/guests.py; Remove-Item {WT}/x": ("deny", "delete"),
    f"{Q}/ruff.exe check --no-fix {WT}/room/guests.py > C:/Users/someone/x.txt": ("escalate", "shell write outside the tree"),
    f"git -C {WT} show f117c2bc:room/guests.py > C:/Users/someone/base.py": ("escalate", "shell write outside the tree"),
    "mkdir -p C:/Users/someone/zz": ("escalate", "shell write outside the tree"),
    # P23-274: a hex blob piped to the lint is exempt only with both driver switches; without them the pipe asks (P23-260's guard)
    f"git -C {WT} show f117c2bc:room/guests.py | {Q}/ruff.exe check --no-fix --no-cache --isolated --stdin-filename room/guests.py -":
        ("escalate", "git read effects"),
}


class ValQcaReads(Frozen):
    TEXT = TEXT

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = str(pathlib.Path(self._tmp.name))
        self.r = rules.Rules(config.RULES, permissions_of=lambda c: (), bound_of=lambda c: [])
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, command):
        return self.r.evaluate("Bash", {"command": command}, self.ws, self.ws, chair=chair)

    def test_the_flat_literal_forms_are_allowed_by_default_for_val_and_qca(self):
        for chair in ("vali4", "qc_a4"):
            for cmd in FLAT_ALLOWED:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, cmd)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_a_shell_variable_or_loop_still_asks_oc_because_the_resolver_cannot_read_it(self):
        for chair in ("vali4", "qc_a4"):
            for cmd in VARIABLE_FORMS:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, cmd)
                    self.assertEqual((v["disposition"], v["class"]), ("escalate", "unjudged"), v)

    def test_a_secret_a_config_surface_a_delete_and_a_write_outside_the_tree_keep_their_verdicts(self):
        for chair in ("vali4", "qc_a4"):
            for cmd, want in FENCED.items():
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, cmd)
                    self.assertEqual((v["disposition"], v["class"]), want, v)
