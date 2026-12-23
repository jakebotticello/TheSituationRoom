"""The room runs Fable reviews itself (oc#186, oc#188: owner room:132253, 132420, 141134; REV room:138084, 140370; oc
room:138110, 140414). QCA decides each due path with the `fable` tool, and the daemon carries the decision out, one at a
time, as the owner's user and outside any sandbox:

    approve   reviewer.review: the model reads the decided bytes, and the review is written to the room's reviews folder
    decline   recorded at once; nothing runs

    f = Fable(room); f.restore(); f.start()
    f.mark()                                              the poller: marks what the newest move of main changed as due
    f.publish_all(arcs)                                   the poller: each arc's Reviews card, f.card(arc), from one read
    f.listed(arc)                                         the arc's due paths, each with any open decision
    f.read(arc, path, sha)                                a credited review's whole text, bounded, for QCA to rule from
    f.decide(chair, arc, op, path, sha, reason, focus)    records the decision; an approval goes to the worker
    f.carry(ev)                                           one decision carried out; its outcome recorded and said

The due set (oc#189, REV room:139612, oc room:139627) is the code and canon each observed move of main changed (the owner
room:1599324), less what the room writes itself (orch room:1600161): one "fable_due" event per move names its paths at
their disk sha. A path is due while disk still holds those bytes and no outcome at them discharges it.

Room events are the only review ledger. A decision, its outcome and the one-time import are events with meta.event
"fable", so a sandboxed QCA can't lose one (note room:138005), and a decision the restart cut short is carried out again at
boot. The import (restore) reads the Fable hook's _state.json once, read-only, for outcomes that already discharge a due
row's bytes (REV room:140370), and the room never reads or writes the hook's files after it.
"""
import json
import os
import queue
import subprocess
import threading
import time
from functools import cached_property
from itertools import islice
from types import SimpleNamespace

from . import changelog, cli_path, config, db, ledger, registry, reviewer, reviews, roomconfig, shim
from .jsonstore import file_sha256

EVENT = "fable"
OPS = ("approve", "decline")
DISCHARGES = ("reviewed", "declined")
DUE = "fable_due"
DUE_BASE = "a4d40f1bdc26d6f3fe6436c43c7795a3241aa26b"    # the due set starts here, forward only (oc room:139627)
GENERATED = (".canon-manifest.json",)                    # tracked, but canon_filer writes it
# Renders of the log and the phase DB (changelog.py, phases.py), lower-case path prefixes: nobody authors them.
ROOM_WRITTEN = ("canon/changelog/", "canon/phases.json", "canon/build-specs/the_room_p6_ledger.md",
                "canon/build-specs/the_room_p6_ledger/")
CARD_MAX = 8                                             # the card's approved and declined lists
SNIFF = 8192
DORMANT_POLL_S = 5                                       # how often a held review looks for the room to leave Dormant
QUEUE_MAX = 128                                          # decision ids the worker's queue holds; the decision events are the backlog
REFILL_S = 30                                            # an idle worker looks this often for decisions a full queue turned away
# orch#108 (REV room:584636, canary room:584588): the model call sees only these variables, matched case-insensitively and
# copied only when present. No CLAUDE_ or ANTHROPIC_ variable and no room token reaches it.
ENV_ALLOW = frozenset({"APPDATA", "COMSPEC", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "PATH", "PATHEXT", "PROGRAMDATA",
                       "PROGRAMFILES", "PROGRAMFILES(X86)", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "USERNAME",
                       "USERPROFILE"})


class FableError(Exception):
    """A decision the room refuses. The message is what QCA reads."""


def model_env(environ=os.environ):
    """The daemon's environment cut to ENV_ALLOW."""
    return {k: v for k, v in environ.items() if k.upper() in ENV_ALLOW}


def run_in_job(argv, timeout, data=b"", cwd=None):
    """shim.run_in_job with model_env() as the child's whole environment, so no model call outlives the run. The bare name
    `claude` the reviewer builds is resolved here, as every other site does (cli_path), and any other argv runs as given."""
    if argv and argv[0] == "claude":
        argv = [cli_path.find("claude") or "claude", *argv[1:]]
    return shim.run_in_job(argv, timeout, env=model_env(), data=data, cwd=cwd, what="the model call")


def _reviewable(repo, rel):
    """True when a path a move changed is for QCA to decide: not generated or room-written, on disk, and text (no NUL in
    its first SNIFF bytes, so a tracked image or archive is left out without an extension list)."""
    low = rel.lower()
    if low.startswith(ROOM_WRITTEN) or os.path.basename(low) in GENERATED:
        return False
    try:
        with open(os.path.join(repo, rel), "rb") as fh:
            return b"\0" not in fh.read(SNIFF)
    except OSError:                                # deleted by the move
        return False


def _names(file, rel):
    """True when a change row's file is this repo-relative path, written relative or from any tree (a worktree's)."""
    file, rel = file.replace("\\", "/").lower(), rel.lower()
    return file == rel or file.endswith("/" + rel)


class Snapshot:
    """One read of the Fable events and due marks, each walked once when first asked and filed by lower-cased arc, so a
    card costs its arc's events, not the whole history once per question. publish_all() shares one across a pass; every
    other caller makes its own, so nothing outlives a call or a tick."""

    def __init__(self, store):
        self.store = store

    @cached_property
    def fable(self):
        """.by: {(arc, op): events in log order}; .open: every arc's decisions with no outcome, oldest first;
        .reasons: {decline decision id: reason}, any arc."""
        by, decisions, done, reasons = {}, [], set(), {}
        for e in self.store.bucket(("event", EVENT)):
            meta = e["meta"]
            op = meta.get("op")
            by.setdefault(((e.get("arc") or "").lower(), op), []).append(e)
            if op == "outcome":
                done.add(meta.get("decision"))
            elif op in OPS:
                decisions.append(e)
                if op == "decline":
                    reasons[e["id"]] = meta.get("reason")
        return SimpleNamespace(by=by, open=[e for e in decisions if e["id"] not in done], reasons=reasons)

    @cached_property
    def marks(self):
        """{arc: due events in log order}"""
        marks = {}
        for e in self.store.bucket(("event", DUE)):
            marks.setdefault((e.get("arc") or "").lower(), []).append(e)
        return marks


class Fable:
    def __init__(self, room, run=run_in_job, reviews_dir=None, legacy_state=None, repo=None, arc=None):
        self.room, self.run = room, run
        self.reviews_dir = str(reviews_dir or config.FABLE_REVIEWS_DIR)
        self.legacy_state = str(legacy_state or os.path.join(config.REVIEWS_DIR, "_state.json")) if legacy_state or config.REVIEWS_DIR else None
        self.repo, self.arc = str(repo or config.PROJECT_DIR), arc or config.ROOM_ARC
        self.work = queue.Queue(QUEUE_MAX)         # decision ids, not events: the log holds the decisions, read when the worker takes one
        self._stranded = []                        # decisions whose outcome could not be recorded this boot
        self._lock = threading.Lock()              # a path's due check and its decision are one step
        self._qlock = threading.Lock()             # _held and _behind: an id is queued once, from the offer until its step is done
        self._held = set()                         # ids queued or in the worker's hand
        self._behind = False                       # a decision was turned away by a full queue: the worker refills after progress

    def _events(self, op):
        return [e for e in self.room.store.bucket(("event", EVENT)) if e["meta"].get("op") == op]

    # ---- the due set (oc#189) ----------------------------------------------------------------------------------------
    def _marks(self, arc, shot=None):
        return (shot or Snapshot(self.room.store)).marks.get((arc or "").lower(), [])

    def _is_commit(self, sha):
        """True when `sha` is a commit in this repo; False only for git's own "Not a valid object name". Any other git
        failure (no repo, a timeout) is raised, not read as a missing base."""
        try:
            changelog.git(self.repo, "cat-file", "-e", f"{sha}^{{commit}}")
            return True
        except changelog.ChangelogError as e:
            if "Not a valid" in str(e):
                return False
            raise

    def mark(self):
        """Record what the newest rendered move of main changed, once per head. The changelog's rendered moves are the
        source, so nothing else watches main. Every move since the last mark folds into ONE diff hashed from disk and keyed
        to the current head (REV room:139612). While main is past the newest rendered move, disk may hold later bytes than
        that move, so nothing is recorded until the changelog catches up. -> the event, or None."""
        store = self.room.store
        rendered = next((e for e in reversed(store.bucket(("event", changelog.RENDERED))) if e.get("arc") == self.arc), None)
        if rendered is None:
            return None
        head = rendered["meta"]["head"]
        marks = self._marks(self.arc)
        old = marks[-1]["meta"]["head"] if marks else DUE_BASE
        if head == old or changelog.git(self.repo, "rev-parse", "--verify", "refs/heads/main").strip() != head:
            return None
        if not marks and not self._is_commit(DUE_BASE):
            # A repo that is not tsar's has no DUE_BASE: its first mark is a baseline at the rendered head, forward only
            # (oc#269, REV room:279808). Not "reviewed": no path is due until a later move changes some.
            return db.record(self.room.log, store, frm="room", to=["room"], kind="system", arc=self.arc,
                             body=f"fable baseline, forward only, at main {head[:12]}: no paths due",
                             meta={"event": DUE, "old": head, "head": head, "paths": []})
        base = changelog.window_base(self.repo, old, head)           # main amended past the last mark: start at the merge-base
        rels = [p for p in changelog.git(self.repo, "diff", "--name-only", "-z", base, head).split("\0") if p]
        commits = changelog.git(self.repo, "rev-list", f"{base}..{head}").split()
        landed = [r for r in ledger.change_rows(store, self.arc) if r["sha"] and any(c.startswith(r["sha"]) for c in commits)]
        peer = registry.shared_role(self.repo, self.arc) == "peer"      # a peer queues only what its own landed rows name
        paths = []
        for rel in filter(lambda r: _reviewable(self.repo, r) and (not peer or any(_names(f, r) for row in landed for f in row["files"])), rels):
            full = os.path.normpath(os.path.join(self.repo, rel))
            author = next((r["chair"] for r in reversed(landed) if any(_names(f, rel) for f in r["files"])), None)
            paths.append({"path": full, "sha": file_sha256(full), "author": author})
        return db.record(self.room.log, store, frm="room", to=["room"], kind="system", arc=self.arc,
                         body=f"fable due at main {head[:12]}: {len(paths)} paths from {base[:12]}"
                              + (f"; main was rewritten past the last mark {old[:12]}" if base != old else ""),
                         meta={"event": DUE, "old": old, "base": base, "head": head, "paths": paths})

    def _discharged(self, arc, shot):
        """{(path key, sha)} that an outcome or the import discharges on this arc."""
        here = (arc or "").lower()
        rows = [(e["meta"]["path"], e["meta"]["sha"], e["meta"]["status"]) for e in shot.fable.by.get((here, "outcome"), [])]
        rows += [(p["path"], p["sha"], p["status"]) for e in shot.fable.by.get((here, "import"), []) for p in e["meta"]["paths"]]
        return {(reviews._key(path), sha) for path, sha, status in rows if status in DISCHARGES}

    def _due(self, arc, shot=None):
        """Each path's newest mark on this arc, due while the file is still those bytes and nothing discharges them."""
        shot = shot or Snapshot(self.room.store)
        newest = {}
        for ev in self._marks(arc, shot):
            for p in ev["meta"]["paths"]:
                newest[reviews._key(p["path"])] = dict(p, at=ev.get("ts"))
        done = self._discharged(arc, shot) if newest else set()
        rows = [{"path": p["path"], "file": os.path.basename(p["path"]), "seat": p["author"], "queued_at": p["at"],
                 "sha": p["sha"]} for key, p in newest.items()
                if (key, p["sha"]) not in done and file_sha256(p["path"]) == p["sha"]]
        return sorted(rows, key=lambda d: d["queued_at"] or "")

    # ---- QCA's side --------------------------------------------------------------------------------------------------
    def open_decisions(self, shot=None):
        """Decisions with no outcome yet, oldest first."""
        return (shot or Snapshot(self.room.store)).fable.open

    def listed(self, arc, shot=None):
        shot = shot or Snapshot(self.room.store)
        held = {reviews._key(e["meta"]["path"]): e["id"] for e in self.open_decisions(shot)}
        return [dict(d, decided=held.get(reviews._key(d["path"]))) for d in self._due(arc, shot)]

    # ---- the cockpit's Reviews card (engi3#14, the owner room:1599557) -----------------------------------------------------
    def card(self, arc, shot=None):
        """{due, approved, declined} for the arc. due awaits QCA's decision (a failed or stale run shows there again).
        approved is the open approvals (pending: queued or running), oldest first, then the reviews written, newest first;
        declined is newest first. Each of the last two holds CARD_MAX at most."""
        here = (arc or "").lower()

        def row(ev, **extra):
            path = ev["meta"]["path"]
            return {"path": path, "file": os.path.basename(path), "sha": ev["meta"]["sha"], "at": ev.get("ts"), **extra}

        def first(events, key, value):
            """The first CARD_MAX of this arc's events whose meta[key] is value: the history grows, the card doesn't."""
            return list(islice((e for e in events if e["meta"][key] == value and (e.get("arc") or "").lower() == here), CARD_MAX))

        shot = shot or Snapshot(self.room.store)
        outcomes = shot.fable.by.get((here, "outcome"), [])[::-1]
        declines = first(outcomes, "status", "declined")
        approved = [row(e, state="pending") for e in first(self.open_decisions(shot), "op", "approve")]
        approved += [row(e, state="reviewed") for e in first(outcomes, "status", "reviewed")]
        return {"due": [d for d in self.listed(arc, shot) if not d["decided"]], "approved": approved[:CARD_MAX],
                "declined": [row(e, reason=shot.fable.reasons.get(e["meta"]["decision"])) for e in declines]}

    def publish(self, arc, shot=None):
        """One arc's card to the store. It is null (the cockpit's unavailable card) only when building it fails, which
        RAISES so the poller names why in errors["reviews"] and the next good pass clears it (Fable F2 on oc#28)."""
        try:
            card = self.card(arc, shot)
        except Exception:
            self.room.store.set_reviews(None, arc=arc)
            raise
        self.room.store.set_reviews(card, arc=arc)

    def publish_all(self, arcs):
        """One reviews pass: every arc's card from one Snapshot, walked when the first card asks."""
        shot = Snapshot(self.room.store)
        for arc in arcs:
            self.publish(arc, shot)

    def read(self, arc, path, sha):
        """The review of these bytes that an outcome or the import credited on this arc, whole up to READ_BYTES, so QCA
        rules from the prose and not only the index (oc room:141433). The file must still name those bytes."""
        if not (isinstance(path, str) and path.strip() and isinstance(sha, str) and reviews.SHA.match(sha)):
            raise FableError("read takes path and sha as the review's outcome names them (sha: lower-case hex)")
        key, here = reviews._key(path), (arc or "").lower()
        rows = [p for e in self._events("import") if (e.get("arc") or "").lower() == here for p in e["meta"]["paths"]]
        rows += [e["meta"] for e in self._events("outcome") if (e.get("arc") or "").lower() == here]
        review = next((r.get("review") for r in reversed(rows) if r.get("status") == "reviewed" and r.get("review")
                       and r["sha"] == sha and reviews._key(r["path"]) == key), None)
        if review is None:
            raise FableError(f"no review of {os.path.basename(path)} at {sha[:12]} is credited on {arc}")
        try:
            with open(review, "rb") as fh:
                data = fh.read()
        except OSError as e:
            raise FableError(f"the review {review} can't be read: {e}") from None
        if f"reviewed_sha256: {sha}\n".encode() not in data.replace(b"\r\n", b"\n"):
            raise FableError(f"{review} doesn't name the bytes {sha[:12]}, so it isn't served as their review")
        return {"path": path, "sha": sha, "review": review, "text": data[:reviewer.READ_BYTES].decode("utf-8", "ignore"),
                **({"cut": f"cut at {reviewer.READ_BYTES} bytes"} if len(data) > reviewer.READ_BYTES else {})}

    def decide(self, chair, arc, op, path, sha, reason=None, focus=None):
        if not (isinstance(path, str) and path.strip() and isinstance(sha, str) and reviews.SHA.match(sha)):
            raise FableError("approve and decline take path and sha as `fable list` shows them (sha: lower-case hex)")
        if not all(v is None or isinstance(v, str) for v in (reason, focus)):
            raise FableError("reason and focus are strings")
        reason, focus = (reason or "").strip(), (focus or "").strip()
        if op == "decline" and not reason:
            raise FableError("decline needs a reason: the room keeps it as the record of why")
        if op == "approve" and reason:
            raise FableError("reason belongs to decline; an approval runs the review and carries no reason")
        if focus and (op != "approve" or len(focus) > reviewer.FOCUS_MAX or "\n" in focus):
            raise FableError(f"focus is one line of at most {reviewer.FOCUS_MAX} characters, and only an approval takes it")
        key = reviews._key(path)
        with self._lock:
            row = next((d for d in self._due(arc) if reviews._key(d["path"]) == key), None)
            if row is None:
                raise FableError(f"{path} is not due for review on {arc}; `fable list` shows what is")
            if row["sha"] != sha:
                raise FableError(f"{row['file']} is at {(row['sha'] or 'missing')[:12]} now, not {sha[:12]}: list again "
                                 "and decide on the bytes that are there")
            held = next((e for e in self.open_decisions() if reviews._key(e["meta"]["path"]) == key), None)
            if held is not None:
                raise FableError(f"{row['file']} is already decided ({held['meta']['op']}, {held['id']}); the room is "
                                 "carrying it out and will tell you")
            meta = {"event": EVENT, "op": op, "path": row["path"], "sha": sha, "decider": chair, "author": row.get("seat"),
                    **({"reason": reason} if reason else {}), **({"focus": focus} if focus else {})}
            ev = db.record(self.room.log, self.room.store, frm=chair, to=["room"], kind="system", arc=arc,
                           body=f"fable {op} {row['file']} at {sha[:12]}" + (f": {reason}" if reason else "")
                           + (f" (focus: {focus})" if focus else ""), meta=meta)
            if op == "decline":
                self._step(ev)                     # nothing runs, so its outcome is recorded now
        if op == "approve":
            self._offer(ev["id"])                  # a full queue leaves the recorded decision open for the worker's refill
        return {"id": ev["id"], "op": op, "path": row["path"], "sha": sha,
                "state": "queued" if op == "approve" else "declined",
                "note": "the room runs it and says the outcome to you" if op == "approve" else "recorded in the room"}

    # ---- the worker ----------------------------------------------------------------------------------------------------
    def restore(self):
        """At boot: the one-time import, then every decision with no outcome back to the worker. A review the restart
        killed runs again, and one already written for those bytes is credited without a second model call. The queue takes
        the first QUEUE_MAX; the worker refills the rest as it makes progress."""
        self.import_legacy()
        self._refill()

    def _offer(self, did):
        """Queue a decision id without blocking, once. A full queue is not an error: the decision stays open and the
        worker's refill brings it back. -> whether it is queued."""
        with self._qlock:
            if did in self._held:
                return True
            try:
                self.work.put_nowait(did)
            except queue.Full:
                self._behind = True
                return False
            self._held.add(did)
            return True

    def _refill(self):
        """Offer open decisions, oldest first, until the queue is full. Skips what is already queued or in the worker's hand
        (_held) and what stranded this boot (a failed outcome record is carried out by the next boot, never retried here)."""
        with self._qlock:
            self._behind = self.work.full()
        if self._behind:
            return
        with self._lock:                           # decide() holds it from a decline's record to its outcome: never queue it between
            for ev in self.open_decisions():
                if ev["id"] not in self._stranded and not self._offer(ev["id"]):
                    return

    def _hydrate(self, did):
        """The decision event a queued id names, read from the log when the worker takes it."""
        rowid = did.partition(":")[2]
        ev = self.room.log.get(rowid) if did.startswith("room:") and rowid.isdigit() else None
        meta = (ev or {}).get("meta") or {}
        if meta.get("event") != EVENT or meta.get("op") not in OPS:
            raise FableError(f"{did} is not a recorded Fable decision")
        return ev

    def import_legacy(self):
        """Once per arc, read-only (REV room:140370): the hook ledger's outcomes that already discharge a due row's bytes.
        A review counts only while its file is there with a findings index. An unreadable ledger records nothing and is
        named in errors, so the next boot tries again. -> the event, or None."""
        if config.PROJECT != "tsar" or self.legacy_state is None:      # P49-13: no hook ledger is set, so there is nothing to import
            return None
        if any((e.get("arc") or "").lower() == self.arc.lower() for e in self._events("import")):
            return None
        try:
            with open(self.legacy_state, encoding="utf-8") as fh:
                state = json.load(fh)
            if not isinstance(state, dict):
                raise ValueError("not a JSON object")
        except (OSError, ValueError) as e:
            self.room.store.set_error(EVENT, f"the one-time import of {self.legacy_state} didn't run, so it runs again at "
                                             f"the next boot: {type(e).__name__}: {e}")
            return None
        paths = []
        for row in self._due(self.arc):
            entry = state.get(reviews._key(row["path"]))
            if not isinstance(entry, dict) or entry.get("sha") != row["sha"]:
                continue
            if entry.get("decision") in ("reviewed", "skipped") and reviewer.findings(entry.get("review")) is not None:
                paths.append({"path": row["path"], "sha": row["sha"], "status": "reviewed", "review": entry["review"]})
            elif entry.get("decision") == "declined":
                paths.append({"path": row["path"], "sha": row["sha"], "status": "declined"})
        return db.record(self.room.log, self.room.store, frm="room", to=["room"], kind="system", arc=self.arc,
                         body=f"fable import: {len(paths)} due paths already discharged in {self.legacy_state}",
                         meta={"event": EVENT, "op": "import", "source": self.legacy_state, "paths": paths})

    def start(self):
        threading.Thread(target=self._loop, name="fable-review", daemon=True).start()

    def _loop(self):
        while True:
            try:
                did = self.work.get(timeout=REFILL_S)
            except queue.Empty:
                if self._behind:
                    self._refill()
                continue
            self._run(did)
            if self._behind:
                self._refill()

    def _run(self, did):
        """One queued id: read its decision, wait out Dormant, carry it. The id stays held until its step is done, so a refill
        never queues the decision in the worker's hand a second time."""
        try:
            try:
                ev = self._hydrate(did)
            except Exception as e:                 # noqa: BLE001 — a decision the log cannot give is named like a stranded one
                self._strand(did, e)
                return
            while ev["meta"]["op"] == "approve" and self._dormant():
                time.sleep(DORMANT_POLL_S)         # Dormant (P11-5): a queued paid review waits for Live; a running one finished
            self._step(ev)
        finally:
            with self._qlock:
                self._held.discard(did)

    def _dormant(self):
        mode = getattr(self.room, "mode", None)
        return mode is not None and mode.name() == "dormant"

    def _step(self, ev):
        """One decision. An outcome that can't be recorded leaves its decision open, so it is named in /api/state errors
        until the restart that carries it out again; a later success never clears it (cxqc room:140772). The worker lives
        on for the decisions behind it (Fable F2 on e6d8f82b, cxqc room:140482)."""
        try:
            self.carry(ev)
        except Exception as e:                     # noqa: BLE001 — named in errors, never raised out of the worker
            self._strand(ev.get("id"), e)

    def _strand(self, did, e):
        self._stranded.append(did)
        self.room.store.set_error(EVENT, f"no outcome recorded for {', '.join(self._stranded)}; each stays open until "
                                         f"a restart carries it out again. Last: {type(e).__name__}: {e}")

    def carry(self, ev):
        """Carry one decision out and record its outcome. A failed run is an outcome QCA reads; only recording the
        outcome can raise."""
        m = ev["meta"]
        try:
            if m["op"] == "decline":
                status, detail, review, model = "declined", "recorded in the room", None, None
            else:
                status, detail, review, model = reviewer.review(m["path"], m["sha"], m.get("focus"), self.run,
                                                                self.reviews_dir, receipt=self._receipt(ev))
        except subprocess.TimeoutExpired:
            status, detail, review, model = ("failed", f"the review passed the {config.FABLE_CEILING_S} s ceiling and was "
                                             "stopped", None, None)
        except Exception as e:                     # noqa: BLE001 — told to QCA and OC, never raised into the worker
            status, detail, review, model = "failed", f"{type(e).__name__}: {e}", None, None
        self._outcome(ev, status, detail, review, model)

    def _receipt(self, ev):
        """The reviewer's per-attempt usage rows, taken as chair "room" in the decision's arc. Telemetry never fails a
        review: a refused or failed row is named in errors and the review goes on."""
        arc = ev.get("arc") or config.ROOM_ARC

        def take(row):
            try:
                self.room.receipts.take("room", arc, None, {"v": 1, "session_id": f"reviewer:{ev['id']}", "counts": {},
                                                           "rows": [row]})
            except Exception as e:                 # noqa: BLE001 — recorded, never fatal to the review
                self.room.store.set_error("fable_receipt", f"{type(e).__name__}: {e}")
        return take

    def _outcome(self, ev, status, detail, review, model):
        m, arc = ev["meta"], ev.get("arc") or config.ROOM_ARC
        name, sha, dec = os.path.basename(m["path"]), m["sha"][:12], ev["id"]
        if status == "reviewed":
            body = (f"Fable reviewed {name} at {sha} ({dec}{f', {model}' if model else ', already on file'}): {review}\n"
                    + (f"Focus: {m['focus']}\n" if m.get("focus") else "") + f"{reviewer.findings(review)}\n"
                    f"The whole review: `fable` op read with this path and sha. Severity is the reviewer's hint. "
                    f"Author: propose a disposition per finding to {m['decider']}, who rules on each.")
            to = list(dict.fromkeys([m["decider"], *filter(None, [m.get("author")])]))
        elif status == "declined":
            body, to = f"Fable decline of {name} at {sha} ({dec}): {detail}.", [m["decider"]]
        else:
            body = (f"Fable {m['op']} of {name} at {sha} {'FAILED' if status == 'failed' else 'is stale'} ({dec}): "
                    f"{detail}. Nothing is credited; list again and decide to retry.")
            to = list(dict.fromkeys([m["decider"], *roomconfig.current().oc_of(arc)]))
        db.record(self.room.log, self.room.store, frm="room", to=to, kind="say", arc=arc, body=body,
                  meta={"event": EVENT, "op": "outcome", "decision": dec, "status": status, "path": m["path"],
                        "sha": m["sha"], **({"review": review} if review else {}), **({"model": model} if model else {})})
