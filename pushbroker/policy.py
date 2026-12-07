"""The broker's enrolled destinations are authority; request data is not."""
import json
import pathlib
import re
from dataclasses import dataclass


class Refused(Exception):
    """A bounded, nonsecret reason suitable for an attempt receipt."""


NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
OID = re.compile(r"[0-9a-f]{40}\Z")
DEST = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")


def fields(body, expected):
    if not isinstance(body, dict):
        raise Refused("request must be an object")
    if set(body) != set(expected):
        raise Refused("request fields missing or unknown")


def name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise Refused("invalid enrolled id")
    return value


def oid(value):
    if not isinstance(value, str) or not OID.fullmatch(value) or value == "0" * 40:
        raise Refused("commit_oid must be full nonzero lowercase SHA-1")
    return value


def destination(owner, repo):
    """The claimed GitHub owner/repo, lowercased (GitHub is case-insensitive), or a named refusal."""
    for part in (owner, repo):
        if not isinstance(part, str) or not DEST.fullmatch(part) or part in (".", ".."):
            raise Refused("invalid GitHub destination")
    return owner.lower(), repo.lower()


MAIN = "refs/heads/main"
ABSENT = "absent"       # an expectation that the branch does not exist yet; never a 40-hex string, so never mistaken for a head
REF = re.compile(r"refs/heads/[A-Za-z0-9][A-Za-z0-9._-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,63}){0,3}\Z")


def ref(value):
    """A branch ref as a full name, or a named refusal. No tag, delete, `+`, `:` or option form can match."""
    if (not isinstance(value, str) or not REF.fullmatch(value) or ".." in value
            or any(part.endswith((".", ".lock")) for part in value.split("/"))):
        raise Refused("invalid branch ref")
    return value


def expectation(value):
    """The engine's expected state from a request's `expect`: {"head": oid} -> oid, {"absent": true} -> ABSENT, anything else refused.
    An omitted `expect` is not this function's business: it is None, which is different from ABSENT."""
    if isinstance(value, dict) and set(value) == {"head"}:
        return oid(value["head"])
    if isinstance(value, dict) and set(value) == {"absent"} and value["absent"] is True:
        return ABSENT
    raise Refused("expect must be {head: oid} or {absent: true}")


def request(body):
    fields(body, ("owner", "repo", "commit_oid"))
    return (*destination(body["owner"], body["repo"]), oid(body["commit_oid"]))


def target(body):
    """(owner, repo, commit, ref, expect) of a push request: the three required fields plus an optional `ref` (default main) and `expect`.
    A branch other than main must say what it expects."""
    if not isinstance(body, dict):
        raise Refused("request must be an object")
    if not {"owner", "repo", "commit_oid"} <= set(body) or set(body) - {"owner", "repo", "commit_oid", "ref", "expect"}:
        raise Refused("request fields missing or unknown")
    branch = ref(body["ref"]) if "ref" in body else MAIN
    expect = expectation(body["expect"]) if "expect" in body else None
    if branch != MAIN and expect is None:
        raise Refused("a branch other than main needs an explicit expected head or absence")
    return (*destination(body["owner"], body["repo"]), oid(body["commit_oid"]), branch, expect)


def read_target(body):
    """(owner, repo, ref) of a remote head read: owner and repo are required, `ref` is optional (default main)."""
    if not isinstance(body, dict):
        raise Refused("request must be an object")
    if not {"owner", "repo"} <= set(body) or set(body) - {"owner", "repo", "ref"}:
        raise Refused("request fields missing or unknown")
    return (*destination(body["owner"], body["repo"]), ref(body["ref"]) if "ref" in body else MAIN)


@dataclass(frozen=True)
class Destination:
    """An approved destination as the Git engine sees it; every field comes from a live grant's frozen scope."""
    room_id: str
    owner: str
    repo: str
    account: str
    workspace: pathlib.Path
    directory_id: tuple

    @property
    def remote(self):
        return f"git@github.com:{self.owner}/{self.repo}.git"

    def bundle(self, commit):
        return self.workspace / "_scratch" / "push-bundles" / self.repo / (oid(commit) + ".bundle")


def load(path):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Refused("protected enrollment unavailable or malformed") from None
