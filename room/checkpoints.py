"""Fold checkpoints in SHADOW (G31 slice 1; orch 676937, REV 676904). Nothing here deletes, hides or changes a row or a reader.

A checkpoint is the whole state of one registered fold as of a rowid, written beside the log (`fold_checkpoints`). The point of
the slice is to learn, on the real log, whether "the checkpoint plus the rows after it" rebuilds exactly the state a whole replay
builds, before any row is ever removed on the strength of one. Two parts, both off unless the room's retention mode says so
(roomconfig `[retention]`):

  Checkpointer  a poller that, when enough rows or time have passed, builds each fold's state at a snapshot head from its last
                checkpoint plus the rows after it, on its OWN read-only connection (the writer connection is held only for the
                one small INSERT), and records a `retention_checkpoint` row naming the rowid it stands at.
  shadow        at boot, after the replay: load the newest checkpoint of each fold, feed it the rows after its rowid, and compare
                its digest with the fold the replay built. One `retention_shadow` row says, per fold, ok / MISMATCH / no checkpoint /
                stale version, and the rowid each compared fold stood at. A MISMATCH also sets the `retention` status error, which
                lives in this process only: the durable record, and what the week gate reads, is the retention_shadow row. A stale
                version or a missing checkpoint compares nothing, so it is never counted as a pass.
"""
import contextlib
import datetime
import hashlib
import pathlib
import sqlite3
import time

from . import db, eviction, foldcodec, receipts
from .store import Store, utc_now

SHADOW_EVENT, CHECKPOINT_EVENT = "retention_shadow", "retention_checkpoint"
ERROR_KEY, REFUSED_KEY = "retention", "retention_on"
KEEP = 2                  # checkpoints kept per fold: the newest, and the one before it
EVERY_S, MIN_ROWS = 6 * 3600, 20000
FIRST_DELAY_S = 300       # the first build waits out the boot
BATCH, PAUSE_S = 2000, 0.005
# The folds a checkpoint can stand in for (G31 design section 1): small state against many rows. inject and batch are not here.
_NAMES = ("delivered", "woke", "inject_done", "batches.batch_acked", "batches.item", "batches.turn")
FOLDS = tuple((name, event, make) for name, event, make in eviction.PLAN if name in _NAMES) + (
    ("receipts", receipts.EVENT, receipts.Keys),)


def effective(mode):
    """The mode this slice acts on. `on` is parsed (the key's final shape) and behaves as `shadow`; run_shadow says so in the log."""
    return "shadow" if mode == "on" else mode


def state_of(fold):
    return {k: v for k, v in vars(fold).items() if not isinstance(v, Store)}


def _fresh(make, attrs=None):
    fold = make(Store())
    if attrs is not None:
        vars(fold).update(attrs)
    return fold


def _ro(path):
    return sqlite3.connect(f"{pathlib.Path(path).resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)


def _rows(conn, event, lo, hi):
    """The events named `event` with lo < rowid <= hi, oldest first, in the stream's shape, a keyset batch at a time."""
    last = lo
    while True:
        rows = conn.execute(f"SELECT {db.EVENT_COLS} FROM events WHERE {db.EVENT_NAME} = ? AND rowid > ? AND rowid <= ?"
                            " ORDER BY rowid LIMIT ?", (event, last, hi, BATCH)).fetchall()
        if not rows:
            return
        last = rows[-1][0]
        yield from (db._event(r) for r in rows)
        time.sleep(PAUSE_S)                               # a first build reads ~400k rows beside a live daemon: yield between batches


SHA_DIFFERS = "the stored sha256 differs from the blob"


def _seed(make, row):
    """-> (the fold to feed, the rowid its state already covers) from the checkpoint `row`; raises CodecError when its blob does not
    match its own sha256 or does not load. A row of another STATE_VERSION is not this function's to read."""
    through, _, blob, sha, _ = row
    if hashlib.sha256(blob.encode("utf-8")).hexdigest() != sha:
        raise foldcodec.CodecError(SHA_DIFFERS)
    return _fresh(make, foldcodec.load(blob)), through


def _start(name, make, row, damaged):
    """`_seed` for a build: a missing or other-version checkpoint starts the fold empty, from rowid 0; so does an unreadable one,
    which is first appended to `damaged` (fold, rowid, a fixed reason that never quotes the blob) for the row that replaces it."""
    if row is not None and row[1] == make.STATE_VERSION:
        try:
            return _seed(make, row)
        except foldcodec.CodecError as e:
            damaged.append({"fold": name, "through": row[0], "reason": "sha256 differs" if str(e) == SHA_DIFFERS else "blob does not load"})
    return _fresh(make), 0


def build(conn, prior=None, damaged=None):
    """-> (head, {fold name: (state_json, state_version)}): every fold's state at the head of ONE read snapshot of `conn`, from its
    checkpoint in `prior` (a usable one) plus the rows after it, else from the whole log. An unreadable prior checkpoint is
    appended to `damaged` (a list) and rebuilt from nothing."""
    damaged = [] if damaged is None else damaged
    conn.execute("BEGIN")                                 # a deferred read transaction: the snapshot starts at the first SELECT
    try:
        head = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0]
        out = {}
        for name, event, make in FOLDS:
            fold, through = _start(name, make, (prior or {}).get(name), damaged)
            for ev in _rows(conn, event, through, head):
                fold.prepare(ev)()
            out[name] = (foldcodec.dump(state_of(fold)), make.STATE_VERSION)
        return head, out
    finally:
        conn.execute("ROLLBACK")


def put(log, store, head, built, build_ms, damaged=()):
    """Record the checkpoints and a `retention_checkpoint` row in ONE small transaction on the writer connection, keep the newest
    KEEP per fold, and publish the row. `damaged` (build's) rides in that row, so the evidence commits with the replacement."""
    made = utc_now()

    def work(tx):
        began = time.monotonic()
        for name, (blob, version) in built.items():
            tx.run("INSERT OR REPLACE INTO fold_checkpoints(name, through_rowid, state_version, state_json, sha256, made_at)"
                   " VALUES (?,?,?,?,?,?)", (name, head, version, blob, hashlib.sha256(blob.encode("utf-8")).hexdigest(), made))
            tx.run("DELETE FROM fold_checkpoints WHERE name = ? AND through_rowid NOT IN"
                   " (SELECT through_rowid FROM fold_checkpoints WHERE name = ? ORDER BY through_rowid DESC LIMIT ?)",
                   (name, name, KEEP))
        write_ms = round((time.monotonic() - began) * 1000)             # the INSERTs and prunes; the row's own insert is not in it
        size = {name: len(blob) for name, (blob, _) in built.items()}
        note = f"; unreadable prior: {', '.join(d['fold'] for d in damaged)}" if damaged else ""
        return tx.event(frm="room", to=["room"], kind="system",
                        body=f"retention checkpoint: {len(built)} folds through room:{head} ({sum(size.values())} bytes), write_ms {write_ms}{note}",
                        meta={"event": CHECKPOINT_EVENT, "through": head, "bytes": size, "build_ms": build_ms, "write_ms": write_ms,
                              "unreadable_prior": list(damaged)})
    ev = log.transact(work)
    db.publish(log, store, ev)
    return ev


class Checkpointer:
    """The poller (runtime: `poller("retention_ckpt", ...)`): one pass builds and records a checkpoint when one is due."""

    def __init__(self, log, store, clock=time.time):
        self.log, self.store, self.clock = log, store, clock
        self.started = clock()

    def due(self, head, prior):
        if any(name not in prior for name, _, _ in FOLDS):
            return True
        if head - min(p[0] for p in prior.values()) >= MIN_ROWS:
            return True
        made = max(datetime.datetime.fromisoformat(p[1].replace("Z", "+00:00")) for p in prior.values())
        return self.clock() - made.timestamp() >= EVERY_S

    def pass_(self):
        if self.clock() - self.started < FIRST_DELAY_S:
            return None
        prior = self.log.checkpoint_meta()
        if not self.due(self.log.head(), prior):
            return None
        prior = self.log.checkpoints()
        began = time.monotonic()
        damaged = []
        with contextlib.closing(_ro(self.log.path)) as conn:
            head, built = build(conn, prior, damaged)
        return put(self.log, self.store, head, built, round((time.monotonic() - began) * 1000), damaged)


def shadow(log, store, have=None):
    """-> (results, through, digests): per fold 'ok' | 'MISMATCH' | 'no checkpoint' | 'stale version'; the rowid each compared fold's
    checkpoint stood at; on a MISMATCH the first 12 hex of the checkpoint's digest and of the replay's (never state content).
    Call it right after the replay, before anything writes: the rows after a checkpoint are read from the log as it stands."""
    have = log.checkpoints() if have is None else have
    results, through, digests = {}, {}, {}
    for name, event, make in FOLDS:
        row = have.get(name)
        if row is None:
            results[name] = "no checkpoint"
            continue
        if row[1] != make.STATE_VERSION:
            results[name] = "stale version"
            continue
        through[name] = row[0]
        try:
            fold, _ = _seed(make, row)
        except foldcodec.CodecError as e:
            results[name], digests[name] = "MISMATCH", [f"unreadable: {e}"]
            continue
        for ev in log.by_kind(event, floor_rowid=row[0]):
            fold.prepare(ev)()
        mine, theirs = foldcodec.digest(state_of(fold)), foldcodec.digest(state_of(store.eager(name)))
        results[name] = "ok" if mine == theirs else "MISMATCH"
        if mine != theirs:
            digests[name] = [mine[:12], theirs[:12]]
    return results, through, digests


def run_shadow(log, store, mode="shadow"):
    """The boot step: compare, write the `retention_shadow` row, and set or clear the `retention` status error. A failure to
    compare is an error on the status line and never stops the boot."""
    began = time.monotonic()
    try:
        have = log.checkpoints()
        results, through, digests = shadow(log, store, have)
    except Exception as e:                                # noqa: BLE001 - the room must boot; the failure must show
        store.set_error(ERROR_KEY, f"shadow compare failed: {type(e).__name__}: {e}")
        return None
    compare_ms = round((time.monotonic() - began) * 1000)
    bad = sorted(n for n, r in results.items() if r == "MISMATCH")
    compared = sorted(n for n, r in results.items() if r in ("ok", "MISMATCH"))
    if bad:
        store.set_error(ERROR_KEY, f"fold checkpoint MISMATCH: {', '.join(bad)} (see the retention_shadow row)")
    elif all(r == "ok" for r in results.values()):        # a partial compare proves nothing about the folds it skipped
        store.set_error(ERROR_KEY, None)
    body = (f"retention shadow: MISMATCH {', '.join(bad)}" if bad else
            f"retention shadow: ok, {len(compared)} of {len(results)} folds compared" if compared else
            "retention shadow: nothing compared (no usable checkpoint yet)") + f", compare_ms {compare_ms}"   # the log tool drops meta
    if mode == "on":                                      # `on` is parsed and refused: nothing deletes in this slice
        note = "retention mode `on` refused: deletion is not built, the room runs shadow"
        store.set_error(REFUSED_KEY, note)
        body = f"{note}; {body}"
    return db.record(log, store, frm="room", to=["room"], kind="system", body=body,
                     meta={"event": SHADOW_EVENT, "mode": effective(mode), "configured": mode, "folds": results, "through": through,
                           "compared": len(compared), "digests": digests, "compare_ms": compare_ms,
                           "bytes": {name: len(have[name][2]) for name in through}})
