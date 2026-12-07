"""orch#144 S7b: the Steward's own judge, and the one place an op becomes a command.

    argv = steward_judge.render(op, args, repo, where=None)      # -> the exact argv list, or ArgError naming the argument
    verdict = steward_judge.judge(" ".join(argv), actor, repo)   # -> a rules verdict: only disposition "allow" may run

The judge is an ISOLATED rules.Rules on room/steward_rules.toml: no roles, no permissions, no boot grants, and the target room's rules.toml
is never read for a Steward call. The engine's builtin secret and config-surface verdicts still run first. The first statement of judge()
refuses any actor that is not STEWARD_ACTOR, before the engine is touched, so a non-Steward invocation never depends on chair-scoped rows
whose unmatched default is allow. The actor is set by the route after it authenticated the Steward's bearer; no request names it.
"""
import pathlib
import re
import threading

from . import rules

STEWARD_ACTOR = "steward"
RULES_PATH = pathlib.Path(__file__).with_name("steward_rules.toml")
REF = re.compile(r"[A-Za-z0-9_][\w./-]{0,99}")          # a branch or ref name: never a leading dash, no space, @ or brace
LEAF = re.compile(r"[A-Za-z0-9_][\w.-]{0,63}")          # one directory name under _scratch/wt
RECEIPT = re.compile(r"[0-9a-f]{32}")
OID = re.compile(r"[0-9a-f]{40}")
_lock = threading.Lock()
_rules = None


class ArgError(ValueError):
    """An op or an argument the route will not render; the sentence names it."""


def _ref(name, value):
    if not (isinstance(value, str) and REF.fullmatch(value)) or ".." in value or "//" in value or value.endswith((".lock", "/", ".")):
        raise ArgError(f"{name} is not a plain ref name")
    return value


def _leaf(name, value):
    if not (isinstance(value, str) and LEAF.fullmatch(value)) or value.endswith((".lock", ".")) or ".." in value:
        raise ArgError(f"{name} is not a plain directory name")
    return value


def _dir(name, value):
    if not (isinstance(value, str) and value and " " not in value and "\\" not in value and ".." not in value):
        raise ArgError(f"{name} is not a plain forward-slash path")
    return value


def _wt(repo, name):
    return f"{repo}/_scratch/wt/{_leaf('name', name)}"


# op -> (the argument names it takes, a function (repo, args) -> the git arguments after `git -C <dir>`, whether it runs in one worktree `where`)
OPS = {
    "fetch": ((), lambda repo, args: ["fetch", "origin"], False),
    "worktree_list": ((), lambda repo, args: ["worktree", "list", "--porcelain"], False),
    "prune": ((), lambda repo, args: ["worktree", "prune"], False),
    "status": ((), lambda repo, args: ["status", "--porcelain=v1", "--untracked-files=all"], True),
    "worktree_add": (("name", "branch", "base_ref"), lambda repo, a: ["worktree", "add", "-b", _ref("branch", a["branch"]), _wt(repo, a["name"]),
                                                                      _ref("base_ref", a["base_ref"])], False),
    "worktree_remove": (("name",), lambda repo, a: ["worktree", "remove", _wt(repo, a["name"])], False),
    "worktree_stash_remove": (("name",), lambda repo, a: ["worktree", "remove", _wt(repo, a["name"])], False),   # the same plain remove, after the route's pinned stash
    "ff": (("source_ref",), lambda repo, a: ["merge", "--ff-only", _ref("source_ref", a["source_ref"])], True),
    "branch_delete": (("branch",), lambda repo, a: ["branch", "-d", _ref("branch", a["branch"])], False),
}


def render(op, args, repo, where=None):
    """-> the argv list for `op`, run in `where` when the op works inside one worktree (resolved by the route from the repo's own worktree
    list, never a request path) and in `repo` otherwise. An unknown op, a missing or extra argument, or an argument that is not a plain name
    raises ArgError naming it. Names and refs are checked against their grammars, and a path element has no space, backslash or `..`; the list is an
    argv (no shell reads it), and the rules file's `simple` check and `\\S+` rows judge the joined command."""
    if op not in OPS:
        raise ArgError(f"op is one of {sorted(OPS)}")
    names, build, inside = OPS[op]
    if not isinstance(args, dict) or set(args) != set(names):
        raise ArgError(f"{op} takes exactly {list(names)}")
    repo = _dir("repo", repo)
    target = _dir("where", where) if inside and where is not None else repo
    if inside and where is None:
        raise ArgError(f"{op} runs in one worktree of the repo")
    return ["git", "-C", target, *build(repo, args)]


def _receipt(value):
    if not (isinstance(value, str) and RECEIPT.fullmatch(value)):
        raise ArgError("the receipt is 32 lowercase hex")
    return value


def render_stash(where, receipt):
    """-> the argv of the backup stash in one worktree: untracked files included, ignored ones not, the message naming the receipt."""
    return ["git", "-C", _dir("where", where), "stash", "push", "-u", "-m", f"steward-backup-{_receipt(receipt)}"]


def render_pin(repo, receipt, oid):
    """-> the argv that pins stash commit `oid` under the tag steward-backup/<receipt>, so a stash drop or reflog expiry cannot lose it."""
    if not (isinstance(oid, str) and OID.fullmatch(oid)):
        raise ArgError("the stash is not a 40-hex commit id")
    return ["git", "-C", _dir("repo", repo), "tag", f"steward-backup/{_receipt(receipt)}", oid]


def _isolated():
    """The one isolated Rules on the Steward's file: no roles, no permissions; boot_reads stays None. bound_of is left at the engine's default,
    which reads the target room's chair bindings, but only a row carrying `protected_write` consults it and no Steward row has one (a test pins that)."""
    global _rules
    with _lock:
        if _rules is None:
            _rules = rules.Rules(path=RULES_PATH, roles_of=lambda chair: (), permissions_of=lambda chair: ())
        return _rules


def judge(command, actor, repo):
    """-> a rules verdict dict. Anything but an exact allow must not run. A non-Steward actor is refused before the engine is called. A file
    that never parsed refuses everything; after one good load the engine keeps the last good rows through a broken or deleted file (a broken
    edit opens nothing new)."""
    if actor != STEWARD_ACTOR:
        return {"class": "steward actor", "disposition": "deny", "rule": "steward_judge", "to": None,
                "why": "only the Steward actor is judged by the Steward's rules"}
    judge_ = _isolated()
    if judge_.current() is None:
        return {"class": "steward rules", "disposition": "deny", "rule": "steward_judge", "to": None,
                "why": f"steward_rules.toml is not loaded: {judge_.error}"}
    return judge_.evaluate("PowerShell", {"command": command}, repo, repo, chair=STEWARD_ACTOR)
