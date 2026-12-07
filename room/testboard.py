"""The test board, read-only: one row per `state\\tests\\<arc>\\*.json`.

ROOM_ARC keeps its configured tests directory and /api/state.tests; other arcs publish under tests_by_arc.

    row  = the file's JSON verbatim: {suite, section, label, passed, total, ok, ran_at, checkout, revision, dirty}
           plus `file` (its name) and `stale: "<why>"` when it isn't a clean run of main's checkout at main's HEAD
    bad  = {suite: <file stem>, ok: false, error: "<why>"}   an unreadable file is a red row, never dropped

state\\ is never web-served; only this list crosses, through the daemon. The list is published only
when a file's name, mtime or size changes, or main's HEAD moves (every row's staleness depends on it), so an idle
board costs no SSE traffic.
"""
import json
import os
import subprocess

from . import config


def stale_reason(row, repo, head):
    """Why a row can't be trusted as main's result, or None. Only a run of main's own checkout, at main's HEAD,
    on a clean tree, counts; a row with no revision (written before provenance) says so."""
    if row.get("error"):
        return None
    if not row.get("revision"):
        return "no revision recorded"
    if row.get("checkout") and os.path.normcase(os.path.abspath(row["checkout"])) != os.path.normcase(os.path.abspath(repo)):
        return f"ran in another checkout: {row['checkout']}"
    if row["revision"] != head:
        return f"ran at {row['revision'][:8]}, main is at {(head or '?')[:8]}"
    return "ran on a dirty tree" if row.get("dirty") else None


class TestBoard:
    def __init__(self, store, root=None, arc=None, repo=None):
        self.store = store
        self.arc = arc or config.ROOM_ARC
        self.root = str(root or (config.TESTS_BOARD if self.arc == config.ROOM_ARC
                                else config.STATE / "tests" / self.arc))
        self.repo = str(repo or config.PROJECT_DIR)
        self._sig = None
        self._head = (None, "")     # (mtime of the reflog, HEAD)

    def head(self):
        """Main's HEAD sha, re-read only when its reflog changes (every call, if the reflog can't be stat'd); "" when
        git can't say."""
        try:
            mtime = os.stat(os.path.join(self.repo, ".git", "logs", "HEAD")).st_mtime_ns
        except OSError:
            mtime = None
        if mtime is None or mtime != self._head[0]:
            try:
                sha = subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, text=True,
                                     timeout=10, check=True).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                sha = ""
            self._head = (mtime, sha)
        return self._head[1]

    def signature(self):
        try:
            names = sorted(n for n in os.listdir(self.root) if n.endswith(".json"))
        except OSError:
            return ()
        out = []
        for n in names:
            try:
                st = os.stat(os.path.join(self.root, n))
                out.append((n, st.st_mtime_ns, st.st_size))
            except OSError:
                out.append((n, None, None))
        return tuple(out)

    def rows(self):
        out, head = [], self.head()
        for name, _, _ in self.signature():
            stem = name[:-5]
            try:
                with open(os.path.join(self.root, name), encoding="utf-8-sig") as fh:
                    row = json.load(fh)
                if not isinstance(row, dict):
                    raise ValueError("not a JSON object")
            except (OSError, ValueError) as e:
                row = {"suite": stem, "ok": False, "error": f"{type(e).__name__}: {e}"}
            why = stale_reason(row, self.repo, head) if self.arc == config.ROOM_ARC else None   # main is this repo's
            out.append(dict(row, file=name, **({"stale": why} if why else {})))
        return out

    def pass_(self):
        sig = (self.signature(), self.head())      # a landing makes every row older without touching a file
        if sig == self._sig:
            return False
        self._sig = sig
        self.store.set_tests(self.rows(), arc=self.arc)
        return True
