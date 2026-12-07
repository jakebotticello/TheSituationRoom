"""P46-2 (the Create Room flow's scaffold step): the two pure reads its prepare and readback make, bound to one create_id.

    prepare(project_dir, create_id, sources=None) -> {"verdict": "new"|"resume"|"fill"|"kept"|"failed", "reason", "group"}
    observe(project_dir, group, sources=None)     -> what is on disk now (the readback), and `complete` when every piece is there

The provenance stamp is `create: <create_id>` in canon/BOOT.md's frontmatter, written by scaffold.scaffold(create_id=...). A bare
folder match is never proof (spine contract rev 3 §2):

    new      the folder is absent or empty: apply runs the scaffold.
    resume   the unfinished-scaffold marker is there: apply resumes it, keeping what exists.
    fill     a git repo with no marker that is not provably this create's finished work: apply fills in what is missing
             (scaffold.py adopt) and overwrites nothing.
    kept     no marker, BOOT.md carries this create_id and observe() says every piece is there: nothing to apply.
    failed   the folder cannot be scaffolded; `reason` names why (nothing was written).

Nothing here writes but apply (scaffold.scaffold). A step that crashed after its intent was saved reads back first (create_flow._phases):
complete and stamped with this create_id is adopted as ours, with its added and kept lists empty (the crash lost them); anything else runs
apply again with the persisted intent, whose `mode` may be stale, because scaffold.scaffold classifies the folder itself.
"""
import os
import pathlib
import re
import subprocess

from . import canon_serve, registry, scaffold
from . import scaffold_text as text
from .create_flow import Step, StepError, done, failed, kept, skipped

STAMP = re.compile(r"(?m)^create: (\S+)[ \t]*\r?$")
FILES = ("CLAUDE.md", "AGENTS.md", "canon/BOOT.md", ".gitignore", "canon/changelog/_README.md", "trash/.gitignore")


def boot_stamp(root):
    """The create_id in canon/BOOT.md's frontmatter, or None (absent, unreadable, or an unstamped file)."""
    try:
        head = (pathlib.Path(root) / "canon" / "BOOT.md").read_text(encoding="utf-8", errors="replace")[:2000]
    except OSError:
        return None
    front = head.split("---", 2)
    found = STAMP.search(front[1]) if head.startswith("---") and len(front) > 2 else None
    return found.group(1) if found else None


def observe(project_dir, group, sources=None):
    """The real state: the marker, `.git`, the stamp, the canon group's root, each expected file and drawer, a foundation file and
    the .gitignore lines still missing. `complete` is true only when nothing is missing and the marker is gone."""
    root = pathlib.Path(project_dir)
    try:
        row = scaffold._read_sources(sources or canon_serve.CONFIG).get(group)
    except scaffold.ScaffoldError:
        row = None                                  # an unreadable file proves nothing: the group is not observed
    group_ok = isinstance(row, dict) and "root" in row and scaffold._key(row["root"]) == scaffold._key(root)
    missing = [rel for rel in FILES if not (root / rel).is_file()] + [d for d in scaffold.DRAWERS if not (root / d).is_dir()]
    foundation = scaffold.has_foundation_doc(root)
    try:
        ignore = scaffold.gitignore_missing((root / ".gitignore").read_bytes().decode("utf-8", errors="surrogateescape"))
    except OSError:
        ignore = list(scaffold.GITIGNORE_WANTED)
    seen = {"marker": (root / scaffold.MARKER).exists(), "git": (root / ".git").exists(), "stamp": boot_stamp(root), "group_ok": group_ok,
            "foundation": foundation, "missing": missing, "ignore_missing": ignore}
    seen["complete"] = (not seen["marker"] and seen["git"] and group_ok and foundation and not missing and not ignore)
    return seen


def wanted(form):
    """The one decision Check and the scaffold step share: the step runs unless the form says scaffold false. A true or an omitted key runs it
    and the folder decides what it does (prepare below); any other value is refused at Check, so no non-literal value ever builds a project
    (orch#11's reason). Omitted used to mean "only an existing repo"; the owner's live Create left it off and failed at git (orch 1005377)."""
    return form.get("scaffold") is not False


def _repo_root(root, run):
    """True when git reads `root` itself as a repo's top level (not a parent's, not a stray `.git` it cannot read)."""
    try:
        top = run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    found = (top.stdout or "").strip()
    return top.returncode == 0 and bool(found) and os.path.normcase(os.path.realpath(found)) == os.path.normcase(os.path.realpath(root))


def prepare(project_dir, create_id, sources=None, run=subprocess.run):
    if not isinstance(project_dir, str) or not pathlib.Path(project_dir).is_absolute():
        return {"verdict": "failed", "reason": "project_dir must be an absolute path string", "group": None}
    root = pathlib.Path(project_dir)
    try:
        group = text.slug(root.name)
    except ValueError as exc:
        return {"verdict": "failed", "reason": str(exc), "group": None}
    try:
        group = scaffold.group_for(scaffold._read_sources(sources or canon_serve.CONFIG), root, group)
    except scaffold.ClashError as exc:
        return {"verdict": "failed", "reason": exc.message, "group": group}
    except scaffold.ScaffoldError:
        pass                                        # an unreadable sources file proves nothing here: scaffold()'s own check refuses it, named
    if root.exists() and not root.is_dir():
        return {"verdict": "failed", "reason": f"{root} is not a folder", "group": group}
    names = [p.name for p in root.iterdir()] if root.exists() else []
    if not names:
        return {"verdict": "new", "reason": None, "group": group}
    if scaffold.MARKER in names:
        return {"verdict": "resume", "reason": "an unfinished scaffold was found", "group": group}
    if ".git" not in names:
        return {"verdict": "failed", "reason": f"{root} is not empty and is neither a git repo nor an unfinished scaffold; pick an empty or new folder, "
                                               "the root of an existing git repo, or send scaffold false", "group": group}
    if not _repo_root(root, run):
        return {"verdict": "failed", "reason": f"{root} has a .git that git does not read as this folder's own repo; pick an empty or new folder, "
                                               "the root of an existing git repo, or send scaffold false", "group": group}
    if boot_stamp(root) == create_id and observe(project_dir, group, sources)["complete"]:
        return {"verdict": "kept", "reason": "this create's scaffold is already complete", "group": group}
    return {"verdict": "fill", "reason": "an existing git repo: only what is missing is added", "group": group}


def _gaps(seen):
    """What observe() found missing, one phrase each."""
    gaps = [text_ for ok, text_ in ((not seen["marker"], "the unfinished-scaffold marker is still there"), (seen["git"], ".git is missing"),
                                    (seen["group_ok"], "the canon group is not registered to this folder"),
                                    (seen["foundation"], "canon/foundation holds no file")) if not ok]
    return gaps + ([f"missing: {', '.join(seen['missing'])}"] if seen["missing"] else []) \
        + ([f".gitignore lacks: {', '.join(seen['ignore_missing'])}"] if seen["ignore_missing"] else [])


class ScaffoldStep(Step):
    """The flow's scaffold step (spine contract rev 3 §2): prepare classifies the folder against THIS create_id, apply is
    scaffold.scaffold(create_id=...), readback is observe(), and a crashed run is `ours` only when BOOT.md carries this create_id and
    observe() says every piece is there. Nothing here overwrites a file, so a fill never reads `foreign`. Echo is path-free."""
    name = "scaffold"

    def __init__(self, sources=None, run=subprocess.run):
        self.sources, self.run = sources, run

    def prepare(self, ctx):
        if not wanted(ctx.form):
            return skipped("the form said scaffold false")            # the one opt-out; a true or omitted key lets the folder decide (wanted)
        got = prepare(ctx.form["project_dir"], ctx.create_id, self.sources, self.run)
        if got["verdict"] == "failed":
            raise StepError(409, f"the project was not scaffolded, and no room was registered. Failed at check: {got['reason']}. "
                                 "Done: nothing. Files left in the folder: none")
        if got["verdict"] == "kept":
            return kept(got["reason"], {"group": got["group"], "canon_group": "present", "git": "kept", "mode": "kept"})
        return {"project_dir": ctx.form["project_dir"], "group": got["group"], "mode": got["verdict"]}

    def apply(self, ctx, intent):
        try:
            claimed = [row["project_dir"] for row in registry.load().values()]       # P46-6: a live room's folder is never a group's gone root
            return scaffold.scaffold(intent["project_dir"], sources=self.sources, create_id=ctx.create_id, claimed=claimed)
        except scaffold.ScaffoldError as exc:
            # orch 989912: a fill the form never asked for (no scaffold key) that meets a canon clash keeps the 409 and names both ways out;
            # only a fill is "an existing repo", so a new or resumed folder gets today's plain text (F1, qc_a 1008681)
            asked = "" if not isinstance(exc, scaffold.ClashError) or ctx.form.get("scaffold") is True or intent["mode"] != "fill" else (
                " The form did not ask for a scaffold, so this was the default fill of an existing repo: resolve the clash, or send scaffold=false.")
            raise StepError(409, f"the project was not scaffolded, and no room was registered. Failed at {exc.step}: {exc.message}.{asked} "
                                 f"Done: {', '.join(exc.done) or 'nothing'}. Files left in the folder: "
                                 f"{', '.join(exc.files_left) or 'none'}") from None

    def readback(self, ctx, intent):
        return observe(intent["project_dir"], intent["group"], self.sources)

    def provenance(self, ctx, intent, observed):
        return "ours" if observed["complete"] and observed["stamp"] == ctx.create_id else "none"

    def adopted(self, ctx, intent, observed):
        return {"group": intent["group"], "canon_group": "present", "git": "kept", "mode": intent["mode"], "added": [], "kept": [],
                "gitignore_added": []}

    def verdict(self, ctx, intent, applied, observed):
        if not observed["complete"]:
            return failed("the scaffold is not complete: " + "; ".join(_gaps(observed)))
        echo = {"group": intent["group"], "canon_group": applied.get("canon_group"), "git": applied.get("git"), "mode": applied.get("mode"),
                "added": applied.get("added", []), "gitignore_added": applied.get("gitignore_added", []), "kept": len(applied.get("kept") or [])}
        if echo["added"] or echo["gitignore_added"] or applied.get("canon_group") in ("added", "replaced"):
            return done(echo)
        return kept("nothing was left to add", echo)
