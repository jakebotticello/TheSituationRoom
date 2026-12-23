"""The test board, read-only: one row per `state\\tests\\<arc>\\*.json`.

ROOM_ARC keeps its configured tests directory and /api/state.tests; other arcs publish under tests_by_arc.

    row  = the file's JSON verbatim: {suite, section, label, passed, total, ok, ran_at, checkout, revision, dirty}
           plus `file` (its name) and `stale: "<why>"` when it isn't a clean run of main's checkout at main's HEAD
    bad  = {suite: <file stem>, ok: false, error: "<why>"}   an unreadable file is a red row, never dropped
    every row also carries `sig`, "<mtime_ns>:<size>" of its file, the identity of THAT result (P54-1)

state\\ is never web-served; only this list crosses, through the daemon. The list is published only
when a file's name, mtime or size changes, main's HEAD moves (every row's staleness depends on it) or a dismissal is
recorded, so an idle board costs no SSE traffic.

P54-1: the owner dismisses a red row with a reason. The dismissal is a room event (meta.event test_dismissed: tests_arc, suite =
the file stem, sig, why, undo, by), so it is durable and auditable; the file is never touched. A row carries `dismissed`
{by, why, event} only while the newest event for its (arc, suite) is not an undo AND its sig is the row's own sig: a new run
rewrites the file, the sig moves, and the dismissal lapses by itself, so it can never hide a later red.
"""
import json
import os
import subprocess

from . import config

EVENT = "test_dismissed"
WHY_MAX = 200


def sig_of(mtime, size):
    return f"{mtime}:{size}"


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


DISMISS_KEYS = ("arc", "suite", "sig", "why", "undo")


def dismiss(body, store, log):
    """POST /api/tests/dismiss {arc, suite, sig, why, undo?} -> {event, arc, suite, sig, action, why}: the owner's Dismiss (or Undo) on
    one row of the card. It refuses, by name, a key it does not handle, a non-string field, a blank reason on a dismissal (a
    reason is the record), and a suite or sig that is not a row the board now publishes for that arc (a newer result moved the
    sig: refused, never recorded). The echo is read back from the store after the write (canon §0.4)."""
    from . import db
    from .writes import RoomError
    if not isinstance(body, dict):
        raise RoomError(400, "/api/tests/dismiss takes a JSON object {arc, suite, sig, why, undo?}")
    extra = sorted(set(body) - set(DISMISS_KEYS))
    if extra:
        raise RoomError(400, f"/api/tests/dismiss does not handle {extra}; it accepts {list(DISMISS_KEYS)}")
    undo = body.get("undo", False)
    if not isinstance(undo, bool):
        raise RoomError(400, "undo must be true or false")
    for name in ("arc", "suite", "sig"):
        if not isinstance(body.get(name), str) or not body[name]:
            raise RoomError(400, f"{name} must be a non-empty string")
    why = body.get("why")
    if not undo:
        why = why.strip() if isinstance(why, str) else ""
        if not why:
            raise RoomError(400, "a dismissal needs a reason: why must be a non-empty string")
        if len(why) > WHY_MAX:
            raise RoomError(400, f"why is over {WHY_MAX} characters")
    elif why is not None:
        raise RoomError(400, "an undo takes no why")
    with store.lock:
        rows = list(store.tests_by_arc.get(body["arc"]) or [])
    row = next((r for r in rows if r.get("file") == body["suite"] + ".json"), None)
    if row is None:
        raise RoomError(404, f"{body['suite']!r} is not a row of the test board for {body['arc']}")
    if row.get("sig") != body["sig"]:
        raise RoomError(409, f"{body['suite']!r} has a newer result than the one on the card (sig {row.get('sig')}); reload and look again")
    if undo != bool(row.get("dismissed")):
        raise RoomError(409, f"{body['suite']!r} is {'not dismissed' if undo else 'already dismissed'}")
    meta = {"event": EVENT, "tests_arc": body["arc"], "suite": body["suite"], "sig": body["sig"], "undo": undo, "by": "jake"}
    if not undo:
        meta["why"] = why
    word = "restored to the card" if undo else f"dismissed: {why}"
    ev = db.record(log, store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC, meta=meta,
                   body=f"test board {body['arc']}: {body['suite']} {word}")
    if store.events.get(ev["id"]) is None:
        raise RoomError(500, f"the dismissal of {body['suite']!r} was recorded but is not in the store")
    return {"event": ev["id"], "arc": body["arc"], "suite": body["suite"], "sig": body["sig"], "action": "undo" if undo else "dismiss",
            "why": why}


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

    def dismissals(self):
        """{file stem: its newest test_dismissed event's meta} for this board's arc; an undo removes the entry."""
        out = {}
        for ev in self.store.bucket(("event", EVENT)):
            meta = ev.get("meta") or {}
            if meta.get("tests_arc") != self.arc or not isinstance(meta.get("suite"), str):
                continue
            if meta.get("undo"):
                out.pop(meta["suite"], None)
            else:
                out[meta["suite"]] = dict(meta, event_id=ev["id"])
        return out

    def rows(self):
        out, head, dismissed = [], self.head(), self.dismissals()
        for name, mtime, size in self.signature():
            stem = name[:-5]
            try:
                with open(os.path.join(self.root, name), encoding="utf-8-sig") as fh:
                    row = json.load(fh)
                if not isinstance(row, dict):
                    raise ValueError("not a JSON object")
            except (OSError, ValueError) as e:
                row = {"suite": stem, "ok": False, "error": f"{type(e).__name__}: {e}"}
            why = stale_reason(row, self.repo, head) if self.arc == config.ROOM_ARC else None   # main is this repo's
            row = dict(row, file=name, sig=sig_of(mtime, size), **({"stale": why} if why else {}))
            held = dismissed.get(stem)
            if held and held.get("sig") == row["sig"]:
                row["dismissed"] = {"by": held.get("by"), "why": held.get("why"), "event": held["event_id"]}
            out.append(row)
        return out

    def pass_(self):
        # a landing makes every row older without touching a file; a dismissal or an undo changes no file either
        sig = (self.signature(), self.head(), self.store.key_revision(("event", EVENT)))
        if sig == self._sig:
            return False
        self._sig = sig
        self.store.set_tests(self.rows(), arc=self.arc)
        return True
