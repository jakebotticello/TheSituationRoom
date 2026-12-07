"""SKILLCOPY (note room:64857; cxc2 64834; owner 64771): the Desk copies one reviewed in-tree skill file to
~/.claude/skills/<name>/SKILL.md, so a chair installs a skill without the owner. It is not a general ~/.claude exception.

    python -m room.skillcopy <repo-relative source> <name> <source sha256> <absent | target base sha256> [claude | codex]

The optional last word picks the root, ~/.claude/skills (the default) or ~/.codex/skills (oc#214); nothing else is a root.
The source is read from the room's project, config.PROJECT_DIR (oc#289 12e): run the CLI with that room's ROOM_PROJECT_DIR
set, or it reads the daemon's own repo.

rules.py admits exactly that command, from the repo root, by a DESK chair that does not hold OC, as a single-use @OC
grant, and approve.py re-checks the source and the target base at the answer. The copy checks both again, because time
passes between the answer and the run. `check` is the one owner of what may be copied where: the grant's preflight and
the copy both call it.
"""
import hashlib
import os
import pathlib
import re
import sys
import tempfile

from . import config, resolve
from .jsonstore import file_sha256

SKILLS = pathlib.Path.home() / ".claude" / "skills"
CODEX_SKILLS = pathlib.Path.home() / ".codex" / "skills"
ROOT_NAMES = ("claude", "codex")         # oc#214: the only roots, each a fixed constant above, never a path from the command
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
SHA = re.compile(r"[0-9a-f]{64}")
ABSENT = "absent"
USAGE = ("usage: python -m room.skillcopy <repo-relative source> <name> <source sha256> <absent | base sha256> "
         "[claude | codex]")


class Refused(ValueError):
    """Why this copy may not happen. The message is what the Desk and OC read."""


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def root_dir(which):
    """The skills folder a root name stands for, or Refused. Looked up per call, so the two constants stay the only roots."""
    if which not in ROOT_NAMES:
        raise Refused(f"{which!r} is not a skills root: one of {list(ROOT_NAMES)}")
    return CODEX_SKILLS if which == "codex" else SKILLS


def check(src, name, src_sha, base, repo=None, root=None):
    """(the source's bytes, the target path) when copying `src` to the skill `name` is exactly what was asked, else
    Refused. The target is `root/<name>/SKILL.md`, with no link or reparse point on it or any parent, and its base is
    `absent` or the sha256 it has now."""
    repo, root = str(repo or config.PROJECT_DIR), str(root or SKILLS)
    if not NAME.fullmatch(name or ""):
        raise Refused(f"{name!r} is not a plain skill name: a letter or digit, then letters, digits, - or _, "
                      f"at most 64 in all")
    if not SHA.fullmatch(src_sha or "") or not (base == ABSENT or SHA.fullmatch(base or "")):
        raise Refused(f"the source sha256 and the base ({ABSENT!r} or a sha256) must be 64 lowercase hex")
    if (not src or os.path.isabs(src) or resolve.DRIVE_RELATIVE.match(src)
            or {".", ".."} & set(re.split(r"[\\/]", src))):
        raise Refused(f"{src!r} is not a plain repo-relative path")
    full = os.path.join(repo, src)
    if (not resolve.same_forms(full) or not os.path.isfile(full)
            or not resolve.inside(resolve.real(full), resolve.real(repo))):
        raise Refused(f"{src!r} is not a regular file inside the repo, reached without a link")
    with open(full, "rb") as fh:
        data = fh.read()
    if _sha(data) != src_sha:
        raise Refused(f"{src} is sha256 {_sha(data)} now, not {src_sha}: its bytes changed after review")
    target = os.path.join(root, name, "SKILL.md")
    if not os.path.isdir(root):
        raise Refused(f"the skills folder {root} does not exist")
    for p in (root, os.path.dirname(target), target):
        if os.path.lexists(p) and not resolve.same_forms(p):
            raise Refused(f"{p} is, or sits under, a link or reparse point: the copy writes only a plain file")
    if os.path.lexists(target) and not os.path.isfile(target):
        raise Refused(f"{target} is not a regular file")
    now = file_sha256(target) if os.path.lexists(target) else ABSENT
    if now != base:
        raise Refused(f"{target} is {now} now, not {base}: the base changed after review")
    return data, target


def copy(src, name, src_sha, base, repo=None, root=None):
    """Check, then replace only the target, atomically: the bytes written are the bytes whose sha was checked."""
    data, target = check(src, name, src_sha, base, repo, root)
    folder = os.path.dirname(target)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".SKILL.md.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return target


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (4, 5):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        target = copy(*args[:4], root=root_dir(args[4] if len(args) == 5 else "claude"))
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    how = "created" if args[3] == ABSENT else f"replaced base {args[3]}"
    print(f"copied {args[0]} (sha256 {args[2]}) to {target}, {how}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
