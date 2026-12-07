"""room/seat_trust.py (P19-27, oc#257): a Claude seat started in a folder Claude has never opened boots without waiting at its folder-trust dialog.

Claude stops a pane at that dialog until ~/.claude.json holds the folder's trust key, and nothing in the room answered it (occupancy
words only a hint). room/trust_step.py already writes that key for a Create, atomically and echo-free; this module calls the same
writer, `trust_step.trust`, unchanged, for a seat's workspace just before spawn_chair opens its pane (Claude reads the file at its own start).

    writes  ~/.claude.json (CLAUDE_CONFIG_DIR's when set) only, never ~/.claude/: projects[<root>].hasTrustDialogAccepted and
            .hasClaudeMdExternalIncludesApproved = true, and the top-level hasCompletedClaudeInChromeOnboarding = true (owner D2
            room:1283400, the user's global setting), nothing else, by trust_step's own checked replace.
    root    the workspace's git top level, else (git says it is no repo) the exact workspace, never a parent. BOTH the workspace and that
            final root must sit inside a folder this room owns: the project folder, the builder worktrees root (worktrees.root(), the
            canonical one, so a sibling root counts) and the chairs root. A workspace under an owned folder whose git top level lies
            outside them (a broader parent repo) is refused; so is any root the room cannot prove.
    echo    one word: "set" or "already" (the keys are written or were there), "refused" (nothing written). It says the writer's result, not that
            Claude's dialog is cleared: trust_step's limits stand (a junction, a different drive letter or case, a CLAUDE_CONFIG_DIR that
            differs in the pane, a live session's write in the gap before the replace). The live walk, a seat in a never-opened folder
            that acks with no click, is the proof.
    never   blocking: a refusal leaves today's behavior (the dialog, and the alarm's hint). The headless stream path is not covered.
"""
import os
import pathlib
import subprocess
import threading

from . import config, resolve, trust_step, worktrees

_LOCK = threading.Lock()         # a room starts several seats at once; trust_step's compare-and-replace would turn one of two racing writers into a refusal


def owned_roots(chairs):
    """The folders a seat's trust may be written for. worktrees.WorktreeRootError when the builders' root cannot be proven."""
    return [config.PROJECT_DIR, worktrees.root(), chairs]


def _top(folder, run):
    """The folder's git top level as git prints it, or None when git AFFIRMS it is no repo (its "not a git repository" answer, asked in
    git's own English). Any other answer (an unsafe-repository or corrupt-repo failure, an empty answer, git not running) is
    trust_step.TrustRefused: only an affirmative non-repo may fall back to trusting the exact workspace."""
    try:
        found = run(["git", "-C", str(folder), "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=30, env={**os.environ, "LC_ALL": "C", "LANGUAGE": "C"})
    except (OSError, subprocess.SubprocessError):
        raise trust_step.TrustRefused("git could not read the folder's root; trust was not written") from None
    top = (found.stdout or "").strip()
    if found.returncode == 0 and top:
        return top
    if found.returncode != 0 and "not a git repository" in (found.stderr or "").lower():
        return None
    raise trust_step.TrustRefused("git did not say whether the folder is a repo; trust was not written")


def seat_trust(workspace, chairs, *, roots=None, path=None, run=subprocess.run, replace=os.replace):
    """-> "set" | "already" | "refused". Never raises. `roots`, `path`, `run` and `replace` are the test seams."""
    try:
        allowed = [resolve.real(str(r)) for r in (owned_roots(chairs) if roots is None else roots)]
        folder = pathlib.Path(workspace)
        if not any(resolve.inside(resolve.real(str(folder)), r) for r in allowed):
            return "refused"
        top = _top(folder, run)
        root = folder.as_posix() if top is None else top
        if not any(resolve.inside(resolve.real(root), r) for r in allowed):
            return "refused"
        with _LOCK:
            return trust_step.trust(root, path, replace)["trust"]
    except (trust_step.TrustRefused, worktrees.WorktreeRootError, OSError, ValueError):
        return "refused"
