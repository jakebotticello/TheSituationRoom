"""The room's one append-only event log: state\\room.db (p2 §3.1).

Every room-native event is one row: a message a chair sends, an approval asked and answered, a
spawn, a death, a daemon boot. Relay-ingested events are NOT copied in — they already live on disk
as relay files, and a second copy is the thing §3.1 forbids. At Phase 4 the relay retires and this
table is the whole log.

🔴 APPEND-ONLY BY CONSTRUCTION, at two levels. The module exposes `append()`, `transact()` and reads
and nothing that rewrites an event, and the database itself carries triggers that ABORT any UPDATE or
DELETE on `events` — so a future caller with a raw connection still cannot rewrite history.

Step 2 (additive, schema version 1): command, outbox, receipt, checkpoint and conversation-index tables
beside `events`. `Log` is the sole connection and transaction owner; every event is written by
`Log._insert` inside one transaction with its conversation-index rows (room/conversation.py's selector).

The row is the Phase 1 event shape, so room events and relay events share one stream, one cursor,
one SSE `append`. A room event's id is `room:<rowid>` and its `source.type` is `room`.
"""
import json
import os
import re
import sqlite3
import threading
import time

from . import conversation
from .store import utc_now

KINDS = frozenset({"say", "ask", "answer", "report", "order", "correction", "system",
                   "tool_call", "tool_result"})

SCHEMA_VERSION = 6
BACKFILL_BATCH = 5000          # rowids scanned per projection catch-up transaction
REPLAY_BATCH = 2000            # events decoded per boot-replay read (Log.since_batches)

# Version 1 (step 2, additive: `events` is untouched). One statement each; applied by Log._apply_1.
MIGRATION_1 = (
    """CREATE TABLE IF NOT EXISTS commands(
         command_id     TEXT PRIMARY KEY,
         principal      TEXT NOT NULL,
         recipient_json TEXT NOT NULL,
         generation     INTEGER,
         epoch          INTEGER,
         payload_sha256 TEXT NOT NULL,
         status         TEXT NOT NULL,
         event_rowid    INTEGER NOT NULL REFERENCES events(rowid))""",
    """CREATE TABLE IF NOT EXISTS delivery_outbox(
         delivery_id    INTEGER PRIMARY KEY AUTOINCREMENT,
         command_id     TEXT NOT NULL REFERENCES commands(command_id),
         event_rowid    INTEGER NOT NULL,
         recipient      TEXT NOT NULL,
         generation     INTEGER,
         epoch          INTEGER,
         body_sha256    TEXT NOT NULL,
         status         TEXT NOT NULL DEFAULT 'intent',
         UNIQUE(command_id, recipient))""",
    """CREATE TABLE IF NOT EXISTS delivery_receipts(
         receipt_id     INTEGER PRIMARY KEY AUTOINCREMENT,
         ts             TEXT NOT NULL,
         chair          TEXT NOT NULL,
         arc            TEXT,
         generation     INTEGER,
         session        TEXT,
         batch_id       TEXT NOT NULL,
         stage          TEXT NOT NULL,
         evidence       TEXT NOT NULL,
         source         TEXT NOT NULL,
         transport      TEXT NOT NULL,
         epoch          INTEGER,
         body_sha256    TEXT,
         payload_sha256 TEXT,
         vendor         TEXT,
         thread_id      TEXT,
         turn_id        TEXT,
         item_id        TEXT,
         UNIQUE(transport, source))""",
    """CREATE TRIGGER IF NOT EXISTS receipts_no_update BEFORE UPDATE ON delivery_receipts
         BEGIN SELECT RAISE(ABORT, 'delivery_receipts is append-only: UPDATE refused'); END""",
    """CREATE TRIGGER IF NOT EXISTS receipts_no_delete BEFORE DELETE ON delivery_receipts
         BEGIN SELECT RAISE(ABORT, 'delivery_receipts is append-only: DELETE refused'); END""",
    """CREATE TABLE IF NOT EXISTS projection_checkpoints(
         name        TEXT PRIMARY KEY,
         version     INTEGER NOT NULL,
         last_rowid  INTEGER NOT NULL,
         state_json  TEXT NOT NULL DEFAULT '{}')""",
    """CREATE TABLE IF NOT EXISTS conv_index(
         arc         TEXT NOT NULL,
         chair       TEXT NOT NULL,
         event_rowid INTEGER NOT NULL,
         PRIMARY KEY(arc, chair, event_rowid)) WITHOUT ROWID""",
)

# Version 2 (step 2b, additive): the index the room's lifecycle readers search by, and the receipts table's key. A lifecycle event
# is named in meta, never in kind, so the expression is the key; a reader's query must spell it exactly as below to use the index.
EVENT_NAME = "json_extract(meta_json, '$.event')"
# The receipts shadow's key mirrors the legacy dedupe (batches.receipt: batch, stage, source), so a source that legitimately writes
# two stages of one batch is accepted by both. Version 1's table keyed (transport, source); it has no writer or reader yet, so it is
# recreated, and refused loudly if it holds a row.
MIGRATION_2 = (
    f"CREATE INDEX IF NOT EXISTS events_meta_event ON events({EVENT_NAME}, rowid)",
    "DROP TABLE IF EXISTS delivery_receipts",
    """CREATE TABLE delivery_receipts(
         receipt_id     INTEGER PRIMARY KEY AUTOINCREMENT,
         ts             TEXT NOT NULL,
         chair          TEXT NOT NULL,
         arc            TEXT,
         generation     INTEGER,
         session        TEXT,
         batch_id       TEXT NOT NULL,
         stage          TEXT NOT NULL,
         evidence       TEXT NOT NULL,
         source         TEXT NOT NULL,
         transport      TEXT NOT NULL,
         epoch          INTEGER,
         body_sha256    TEXT,
         payload_sha256 TEXT,
         vendor         TEXT,
         thread_id      TEXT,
         turn_id        TEXT,
         item_id        TEXT,
         UNIQUE(transport, batch_id, stage, source))""",
    """CREATE TRIGGER receipts_no_update BEFORE UPDATE ON delivery_receipts
         BEGIN SELECT RAISE(ABORT, 'delivery_receipts is append-only: UPDATE refused'); END""",
    """CREATE TRIGGER receipts_no_delete BEFORE DELETE ON delivery_receipts
         BEGIN SELECT RAISE(ABORT, 'delivery_receipts is append-only: DELETE refused'); END""",
)

# Version 3 (L2a, additive): the Desk's two facts, kept as data and judged at read time (desk.py), so a seat's role change never
# needs a rewrite. jake_asks: each ask addressed to the owner. answer_refs: each (ask, answer) pair an answer's refs name, in answer
# rowid order, for any ask. Both mirror desk._asks_to_jake's eligible set (every Log event is a room event).
MIGRATION_3 = (
    """CREATE TABLE IF NOT EXISTS jake_asks(
         ask_rowid INTEGER PRIMARY KEY,
         arc       TEXT)""",
    "CREATE INDEX IF NOT EXISTS jake_asks_arc ON jake_asks(arc, ask_rowid)",
    """CREATE TABLE IF NOT EXISTS answer_refs(
         ask_rowid    INTEGER NOT NULL,
         answer_rowid INTEGER NOT NULL,
         PRIMARY KEY(ask_rowid, answer_rowid)) WITHOUT ROWID""",
    "INSERT OR IGNORE INTO projection_checkpoints(name, version, last_rowid) VALUES ('desk_index', 1, 0)",
)

# Version 4 (L2b A, additive): what the bounded readers search by. relay_mirrors: each relay file's basename that a room event
# mirrors (`meta.relay_files`, the bridge's copy for a relay reader), filed with its event, so "is this file a mirror" is one
# primary-key range instead of a walk of every event. events_ts and events_huddle exist only because Log.mail_to and
# Log.huddle_page need them (the EXPLAINs are in test_db); the lifecycle name needs none, events_meta_event already has it.
MIGRATION_4 = (
    """CREATE TABLE IF NOT EXISTS relay_mirrors(
         filename   TEXT NOT NULL,
         room_rowid INTEGER NOT NULL,
         PRIMARY KEY(filename, room_rowid)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS events_ts ON events(ts)",
    "CREATE INDEX IF NOT EXISTS events_huddle ON events(arc, rowid) WHERE json_extract(meta_json, '$.huddle') = 1",
    "INSERT OR IGNORE INTO projection_checkpoints(name, version, last_rowid) VALUES ('relay_mirrors', 1, 0)",
)
HUDDLE_WHERE = "json_extract(meta_json, '$.huddle') = 1"        # spelled exactly as events_huddle's predicate, or it is not used
MIGRATION_5 = (
    """CREATE TABLE IF NOT EXISTS approval_calls(
         id TEXT PRIMARY KEY, room_id TEXT NOT NULL, arc TEXT NOT NULL, chair TEXT NOT NULL,
         generation INTEGER, session TEXT, vendor TEXT, workspace TEXT,
         identity_json TEXT NOT NULL, call_sha256 TEXT NOT NULL, call_json TEXT NOT NULL,
         state TEXT NOT NULL CHECK(state IN ('pending','denied','allowed')),
         final_event_id TEXT UNIQUE)""",
    """CREATE TABLE IF NOT EXISTS approval_overrules(
         approval_id TEXT PRIMARY KEY REFERENCES approval_calls(id), issue_event_id TEXT NOT NULL UNIQUE,
         mode TEXT NOT NULL CHECK(mode IN ('held','retry')),
         state TEXT NOT NULL CHECK(state IN ('issued','consumed','expired')),
         consumed_event_id TEXT, reason TEXT)""",
    "CREATE INDEX IF NOT EXISTS approval_calls_match ON approval_calls(chair,call_sha256,state)",
)
MIGRATION_6 = (
    """CREATE TABLE IF NOT EXISTS phase_defs(
         arc TEXT NOT NULL, phase_id INTEGER NOT NULL, ordinal INTEGER NOT NULL,
         definition_json TEXT NOT NULL, PRIMARY KEY(arc,phase_id))""",
    """CREATE TABLE IF NOT EXISTS phase_items(
         arc TEXT NOT NULL, item_id TEXT NOT NULL, phase_id INTEGER NOT NULL,
         ordinal INTEGER NOT NULL, revision INTEGER NOT NULL, fields_json TEXT NOT NULL,
         board_keys_json TEXT NOT NULL, spec_part TEXT,
         PRIMARY KEY(arc,item_id), UNIQUE(arc,phase_id,ordinal))""",
    """CREATE TABLE IF NOT EXISTS phase_rulings(
         arc TEXT NOT NULL, event_rowid INTEGER NOT NULL, import_ordinal INTEGER NOT NULL,
         kind TEXT NOT NULL, phase_id INTEGER NOT NULL, item_id TEXT, revision INTEGER,
         original_record_json TEXT NOT NULL,
         PRIMARY KEY(arc,event_rowid,import_ordinal))""",
    "INSERT OR IGNORE INTO projection_checkpoints(name,version,last_rowid) VALUES ('phase_ledger',1,0)",
)
EVENT_COLS = "rowid, ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json"

# The only non-ASCII characters whose Python lower() holds an ASCII one (U+0130 -> "i" + a combining dot, U+212A KELVIN SIGN -> "k"), so
# the only ones through which an ASCII q can match text SQLite's ASCII-only lower() does not fold. A test scans every code point.
FOLDS = ("İ", "K")
_FOLD_TERMS = " OR ".join(f"instr({col}, char({ord(c)})) > 0" for col in ("subject", "body", "frm") for c in FOLDS)


def _q_prefilter(q):
    """-> (SQL, args) to append to a cold SELECT: keep a row unless store.matches() cannot take it for the text `q`. Only an ASCII
    alphanumeric q is filtered (no separator for it to span, so each searched field is tested alone); any other q, or none, is
    ("", []) and every row comes back. A row is kept when a field holds q after SQLite's lower() (ASCII only, like Python's on ASCII), when
    it holds a FOLDS character, or when to_json holds a backslash (a JSON-escaped, so non-ASCII, recipient). Never an exclusion beyond
    that: matches() stays the oracle on what comes back."""
    if not (q and q.isascii() and q.isalnum()):
        return "", []
    fields = " OR ".join(f"instr(lower({col}), ?) > 0" for col in ("subject", "body", "frm", "to_json"))
    return f" AND ({fields} OR instr(to_json, char(92)) > 0 OR {_FOLD_TERMS})", [q.lower()] * 4

# Not a numbered migration (that would bump SCHEMA_VERSION and an older build would then refuse its own log; an older build ignores an
# extra index), and run after _migrate because approval_calls is made by migration 5 (orch#171). approval_calls_arc COVERS the permission
# list's read (approval_overrule.LIST_SELECT): state and final_event_id sit after the large call_json in the row, so without it the
# arc scan read every call_json byte under Log._lock. approval_calls_pending lets the boot recovery read only the pending rows.
APPROVAL_INDEXES = (
    "CREATE INDEX IF NOT EXISTS approval_calls_arc ON approval_calls(arc, id, identity_json, call_sha256, state, final_event_id)",
    "CREATE INDEX IF NOT EXISTS approval_calls_pending ON approval_calls(id) WHERE state = 'pending'",
)

# stall B1: push_client.record looks a broker attempt up INSIDE Log.transact, so an unindexed json_extract scan of this big table held
# Log._lock for 30.9 s (py-spy 10-28 15:09). Each index answers one of that lookup's two spellings (push_client.py:205-206): non-unique
# (the dedupe stays the in-transaction check), partial so only the few push rows are in it, and not a numbered migration, like
# APPROVAL_INDEXES above. A build that fails raises out of Log.__init__, so the room never serves with one absent.
PUSH_INDEXES = tuple(
    f"CREATE INDEX IF NOT EXISTS events_{name} ON events(json_extract(meta_json, '$.{name}'))"
    f" WHERE json_extract(meta_json, '$.{name}') IS NOT NULL" for name in ("push_attempt", "push_submission"))

# The ledger's per-item row state, a projection of its own (phases.fold_state; checkpoint phase_state). Not a numbered migration, as
# the two above: an older build never touches the table, so a rolled-back install still opens, and the first open of this build
# files every phase event from rowid 0 into it. Created after _migrate because the checkpoint table is made by migration 1.
PHASE_STATE = (
    """CREATE TABLE IF NOT EXISTS phase_item_state(
         arc TEXT NOT NULL, item_id TEXT NOT NULL, revision INTEGER NOT NULL, state TEXT NOT NULL,
         home TEXT, trigger_text TEXT, row_version INTEGER NOT NULL, event_rowid INTEGER NOT NULL, PRIMARY KEY(arc,item_id))""",
    "INSERT OR IGNORE INTO projection_checkpoints(name,version,last_rowid) VALUES ('phase_state',1,0)",
)

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS events(
         rowid     INTEGER PRIMARY KEY AUTOINCREMENT,
         ts        TEXT NOT NULL,
         arc       TEXT,
         frm       TEXT NOT NULL,
         to_json   TEXT NOT NULL,
         kind      TEXT NOT NULL,
         subject   TEXT NOT NULL DEFAULT '',
         body      TEXT NOT NULL DEFAULT '',
         refs_json TEXT NOT NULL DEFAULT '[]',
         meta_json TEXT NOT NULL DEFAULT '{}')""",
    """CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
         BEGIN SELECT RAISE(ABORT, 'room.db is append-only: UPDATE refused'); END""",
    """CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
         BEGIN SELECT RAISE(ABORT, 'room.db is append-only: DELETE refused'); END""",
    # Not a numbered migration: that would bump SCHEMA_VERSION and an older build would then refuse to open its own log.
    # Older code never touches this table, so a rolled-back install still opens (take_inbound).
    """CREATE TABLE IF NOT EXISTS inbound(
         source      TEXT NOT NULL,
         delivery_id TEXT NOT NULL,
         event_id    TEXT NOT NULL,
         PRIMARY KEY(source, delivery_id)) WITHOUT ROWID""",
    # G31 slice 1 (room/checkpoints.py): a fold's whole state as of `through_rowid`. Not a numbered migration, as `inbound`: older
    # code never touches it, so a rolled-back install still opens. Nothing is ever deleted on the strength of a row here yet.
    """CREATE TABLE IF NOT EXISTS fold_checkpoints(
         name          TEXT NOT NULL,
         through_rowid INTEGER NOT NULL,
         state_version INTEGER NOT NULL,
         state_json    TEXT NOT NULL,
         sha256        TEXT NOT NULL,
         made_at       TEXT NOT NULL,
         PRIMARY KEY(name, through_rowid)) WITHOUT ROWID""",
)


class LogError(ValueError):
    """An event the log refuses to record. The message names the field."""


def _event(row):
    rowid, ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json = row
    meta = json.loads(meta_json)
    # The owner's attachments (room/attachments.py) ride in meta and are the event's `attachments`: [{id, path, name, ...}]
    files = meta.get("attachments") if isinstance(meta, dict) and isinstance(meta.get("attachments"), list) else []
    ev = {
        "id": f"room:{rowid}", "ts": ts, "arc": arc, "from": frm, "to": json.loads(to_json),
        "kind": kind, "subject": subject, "body": body, "attachments": files, "read_by": [],
        "refs": json.loads(refs_json), "meta": meta,
        "source": {"type": "room", "rowid": rowid},
    }
    if isinstance(meta, dict) and "turn" in meta:
        ev["turn"] = meta["turn"]      # oc room:4945: the sender's turn, beside `ts`; an event without one has no key (null)
    if isinstance(meta, dict) and meta.get("huddle") is True:
        ev["huddle"] = True            # a message to the huddle (room/huddle.py), for the cockpit's feed
    return ev


def _row(frm, to, kind, body, subject, arc, refs, meta):
    """The validated INSERT tuple of one event. Refuses a malformed one by name."""
    if kind not in KINDS:
        raise LogError(f"kind {kind!r} is not one of {sorted(KINDS)}")
    if not isinstance(frm, str) or not frm:
        raise LogError("from must be a non-empty string")
    if isinstance(to, str):
        to = [to]
    if not isinstance(to, list) or not to or not all(isinstance(t, str) and t for t in to):
        raise LogError("to must be a non-empty list of addresses")
    body = body or ""
    subject = subject or next((ln.strip().lstrip("#").strip() for ln in body.split("\n")
                               if ln.strip()), "")[:200]
    return (utc_now(), arc, frm, json.dumps(to), kind, subject, body, json.dumps(list(refs)), json.dumps(meta or {}))


def _index_conv(c, ev, rowid):
    for chair in conversation.chairs_of(ev):
        c.execute("INSERT OR IGNORE INTO conv_index(arc, chair, event_rowid) VALUES (?,?,?)", (ev["arc"], chair, rowid))


def _room_rowid(ref):
    """The rowid a `room:<n>` ref names, else None. ASCII digits only (str.isdigit also takes "²") and within SQLite's
    signed 64 bits, so a stray ref in an old row is skipped instead of making the log unopenable (F3, f-r 216460)."""
    m = re.fullmatch(r"room:([0-9]{1,19})", ref) if isinstance(ref, str) else None
    n = int(m.group(1)) if m else None
    return n if n is not None and n < 2 ** 63 else None


def _index_desk(c, ev, rowid):
    if ev["kind"] == "ask" and "jake" in ev["to"]:
        c.execute("INSERT OR IGNORE INTO jake_asks(ask_rowid, arc) VALUES (?,?)", (rowid, ev["arc"]))
    elif ev["kind"] == "answer":
        for ref in ev["refs"]:
            if (ask := _room_rowid(ref)) is not None:
                c.execute("INSERT OR IGNORE INTO answer_refs(ask_rowid, answer_rowid) VALUES (?,?)", (ask, rowid))


def _index_mirrors(c, ev, rowid):
    files = ev["meta"].get("relay_files") if isinstance(ev["meta"], dict) else None
    for f in files if isinstance(files, list) else ():
        if isinstance(f, str) and f:
            c.execute("INSERT OR IGNORE INTO relay_mirrors(filename, room_rowid) VALUES (?,?)", (os.path.basename(f), rowid))


# The durable read indexes, each written in its event's own transaction (Log._insert) and caught up from its checkpoint at every
# open (Log._catch_up). name -> (a lossless SQL prefilter over `events`, the row writer). A projection's checkpoint is the
# highest rowid it has seen, so an event another binary appended without indexing is filed the next time the Log opens (F3).
def _index_phases(c, ev, rowid):
    if isinstance(ev["meta"], dict) and ev["meta"].get("event") in ("phase_import", "phase_rule", "phase_export"):
        from .phases import fold_sql
        fold_sql(c, ev, rowid)


def _index_phase_state(c, ev, rowid):
    if isinstance(ev["meta"], dict) and ev["meta"].get("event") in ("phase_import", "phase_rule"):
        from .phases import fold_state
        fold_state(c, ev, rowid)


PROJECTIONS = {
    "conv_index": ("(frm = 'jake' OR to_json LIKE '%\"jake\"%')", _index_conv),
    "desk_index": ("kind IN ('ask', 'answer')", _index_desk),
    "relay_mirrors": ("meta_json LIKE '%relay_files%'", _index_mirrors),
    "phase_ledger": ("json_extract(meta_json, '$.event') IN ('phase_import','phase_rule','phase_export')", _index_phases),
    "phase_state": ("json_extract(meta_json, '$.event') IN ('phase_import','phase_rule')", _index_phase_state),
}


class Tx:
    """What a transaction body may do (Log.transact): append an event and run the caller's own constant statements. It holds no
    connection a caller could keep, and it is only valid inside the transact call that made it."""

    def __init__(self, log):
        self._log = log
        self.live = True                       # transact clears it on the way out: a kept Tx must not write on the shared connection

    def _check(self):
        if not self.live:
            raise LogError("a Tx is only valid inside the transact call that made it")

    def event(self, *, frm, to, kind, body="", subject="", arc=None, refs=(), meta=None):
        self._check()
        return self._log._insert(_row(frm, to, kind, body, subject, arc, refs, meta))

    def query(self, sql, args=()):
        self._check()
        return self._log._conn.execute(sql, args).fetchall()

    def run(self, sql, args=()):
        self._check()
        self._log._conn.execute(sql, args)


class OwnedLock:
    """Log._lock: a plain non-reentrant lock that also says who holds it and who waits (orch#134, REV 627830). `owner` is
    (thread ident, monotonic time) from just after an acquire until just before the release; `waiting` is thread ident -> the
    time it began blocking. Both are read by room/slowreq.py WITHOUT taking this lock, so a stall in the database cannot hide
    its own holder. The lock's own behavior is unchanged."""

    def __init__(self, clock=time.monotonic):
        self._lock, self._clock = threading.Lock(), clock
        self.owner = None
        self.waiting = {}

    def acquire(self, blocking=True, timeout=-1):
        me = threading.get_ident()
        if blocking:
            self.waiting[me] = self._clock()
        try:
            got = self._lock.acquire(blocking, timeout)
        finally:
            self.waiting.pop(me, None)
        if got:
            self.owner = (me, self._clock())
        return got

    def release(self):
        self.owner = None
        self._lock.release()

    def locked(self):
        return self._lock.locked()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


class Log:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = OwnedLock()
        self.pub_lock = threading.RLock()     # the one owner of publication: `publish`, `catch_up`
        self.pending = set()      # rowids committed through `transact` and not yet published to a Store (db.publish, db.catch_up)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        try:
            mode = self._conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":      # orch#177: the cold-read connection needs WAL; a rollback journal would let it block a COMMIT
                raise LogError(f"room.db opened in journal mode {mode!r}, not wal: the cold-read connection needs WAL, refusing to open")
            for stmt in SCHEMA:
                self._conn.execute(stmt)
            self._migrate()
            for stmt in APPROVAL_INDEXES + PUSH_INDEXES + PHASE_STATE:
                self._conn.execute(stmt)
            self._catch_up()
            # orch#177: the cold reads (get_many) run on their own connection and lock, so a q= scan never holds `_lock` against writers and
            # the other readers. WAL gives it a fresh snapshot per SELECT; a published row is committed.
            self._read_lock = threading.Lock()
            self._read_conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
            self._read_conn.execute("PRAGMA query_only=ON")
            # P54-50 Fix 7: desk_counts (every /api/state) has its own connection and lock, so a long cold scan holding `_read_lock` never stalls it.
            self._count_lock = threading.Lock()
            self._count_conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
            self._count_conn.execute("PRAGMA query_only=ON")
        except BaseException:
            self._conn.close()                  # a refused or failed open must not leave the file held
            for name in ("_read_conn", "_count_conn"):
                if getattr(self, name, None) is not None:
                    getattr(self, name).close()
            raise

    # ---- schema ---------------------------------------------------------------------------
    def _migrate(self):
        c = self._conn
        c.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        have = c.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
        if have > SCHEMA_VERSION:
            raise LogError(f"room.db is at schema version {have}; this code knows up to {SCHEMA_VERSION}. Refusing to open it")
        if have < 1:
            self._apply_1()
        if have < 2:
            self._apply_2()
        if have < 3:
            self._apply_3()
        if have < 4:
            self._apply_4()
        if have < 5:
            self._ddl(MIGRATION_5, 5)
        if have < 6:
            self._ddl(MIGRATION_6, 6)

    def _apply_2(self):
        """Version 2: the lifecycle index and the receipts table, in one DDL transaction with the version row: a failure rolls
        it all back and the next open retries from version 1. Runs inside the constructor, before the Log is shared."""
        c = self._conn
        c.execute("BEGIN IMMEDIATE")
        try:
            held = c.execute("SELECT COUNT(*) FROM delivery_receipts").fetchone()[0]
            if held:
                raise LogError(f"migration 2 recreates delivery_receipts and it holds {held} row(s): refusing to drop them")
            for stmt in MIGRATION_2:
                c.execute(stmt)
            c.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (2, ?)", (utc_now(),))
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise

    def _apply_1(self):
        """Version 1: the new tables and the conversation index's checkpoint, with the version row in one transaction. The
        index itself is filed by `_catch_up`, which runs after every migration and resumes from the checkpoint."""
        self._ddl(MIGRATION_1 + ("INSERT OR IGNORE INTO projection_checkpoints(name, version, last_rowid)"
                                 " VALUES ('conv_index', 1, 0)",), 1)

    def _apply_3(self):
        """Version 3: the Desk's two fact tables and their checkpoint. Filed by `_catch_up` like the conversation index."""
        self._ddl(MIGRATION_3, 3)

    def _apply_4(self):
        """Version 4: the relay-mirror projection and the two read indexes. Filed by `_catch_up` like the other projections."""
        self._ddl(MIGRATION_4, 4)

    def _ddl(self, statements, version):
        c = self._conn
        c.execute("BEGIN IMMEDIATE")
        try:
            for stmt in statements:
                c.execute(stmt)
            c.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (version, utc_now()))
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise

    def _catch_up(self):
        """File every event after each projection's checkpoint, in batches whose rows and checkpoint commit together. Runs at
        EVERY open (F3, QCA 187799): an event another binary appended without indexing, or a crash midway through the first
        backfill, is filed here instead of staying invisible. A no-op when every checkpoint is at the head."""
        c = self._conn
        head = c.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0]
        for name, (prefilter, write) in PROJECTIONS.items():
            last = c.execute("SELECT last_rowid FROM projection_checkpoints WHERE name = ?", (name,)).fetchone()[0]
            while last < head:
                hi = min(last + BACKFILL_BATCH, head)
                c.execute("BEGIN IMMEDIATE")
                try:
                    for r in c.execute(
                            "SELECT rowid, ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json FROM events"
                            f" WHERE rowid > ? AND rowid <= ? AND {prefilter}", (last, hi)).fetchall():
                        write(c, _event(r), r[0])
                    c.execute("UPDATE projection_checkpoints SET last_rowid = ? WHERE name = ?", (hi, name))
                    c.execute("COMMIT")
                except BaseException:
                    if c.in_transaction:
                        c.execute("ROLLBACK")
                    raise
                last = hi

    # ---- writes ---------------------------------------------------------------------------
    def _insert(self, row):
        """One event row, its projection rows and their checkpoints. The caller holds the lock and an open transaction: the
        one place an event is written, so every writer (say, ask, answer, the owner's POST, the room's own lines) is indexed by
        construction, and a checkpoint is the highest rowid its projection has filed."""
        rowid = self._conn.execute(
            "INSERT INTO events(ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json)"
            " VALUES (?,?,?,?,?,?,?,?,?)", row).lastrowid
        ev = _event((rowid,) + row)
        for _, write in PROJECTIONS.values():
            write(self._conn, ev, rowid)
        self._conn.execute("UPDATE projection_checkpoints SET last_rowid = ? WHERE name IN (%s)"
                           % ",".join("?" * len(PROJECTIONS)), (rowid, *PROJECTIONS))
        return ev

    def append(self, *, frm, to, kind, body="", subject="", arc=None, refs=(), meta=None):
        """Record one event and return it in the stream's shape. Refuses a malformed one by name. The event and its
        conversation-index rows commit together or not at all."""
        row = _row(frm, to, kind, body, subject, arc, refs, meta)
        return self.transact(lambda tx: self._insert(row))

    def transact(self, work):
        """Run `work(Tx)` in one BEGIN IMMEDIATE ... COMMIT under the log's lock and return its result. Any exception rolls
        everything back, so a half-written command never exists."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            tx = Tx(self)
            try:
                out = work(tx)
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            finally:
                tx.live = False
        return out

    def get(self, rowid):
        """One event by rowid, or None: the primary-key lookup a reader uses instead of walking the log."""
        with self._lock:
            row = self._conn.execute(
                "SELECT rowid, ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json"
                " FROM events WHERE rowid = ?", (int(rowid),)).fetchone()
        return _event(row) if row else None

    def get_many(self, rowids, arc=None, frm=None, kind=None, q=None):
        """-> {rowid: event} for the rows among `rowids` that pass the exact column filters (`arc`, `frm`, `kind`; None is no
        filter): the cold read of an evicted batch (store.Store._take). One SELECT on the primary key, on the read connection under
        its own lock, never the log's. With `q`, rows that cannot match it are left out (_q_prefilter), so the caller builds and tests
        only the survivors; it still applies store.matches() to them."""
        rowids = [int(r) for r in rowids]
        if not rowids:
            return {}
        sql = f"SELECT {EVENT_COLS} FROM events WHERE rowid IN ({','.join('?' * len(rowids))})"
        args = list(rowids)
        for column, value in (("arc", arc), ("frm", frm), ("kind", kind)):
            if value:
                sql, args = sql + f" AND {column} = ?", args + [value]
        pre, pre_args = _q_prefilter(q)
        sql, args = sql + pre, args + pre_args
        with self._read_lock:
            rows = self._read_conn.execute(sql, args).fetchall()
        return {r[0]: _event(r) for r in rows}

    def approval_read(self, sql, args=()):
        """A permission reader's constant SELECT, under the sole connection owner's lock."""
        if not sql.lstrip().upper().startswith("SELECT "):
            raise LogError("approval_read accepts only SELECT")
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def phase_read(self, sql, args=()):
        """A ledger reader's constant SELECT under the connection owner's lock."""
        if not sql.lstrip().upper().startswith("SELECT "):
            raise LogError("phase_read accepts only SELECT")
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def checkpoints(self):
        """-> {fold name: (through_rowid, state_version, state_json, sha256, made_at)}: the newest checkpoint of each fold."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, through_rowid, state_version, state_json, sha256, made_at FROM fold_checkpoints c"
                " WHERE through_rowid = (SELECT MAX(through_rowid) FROM fold_checkpoints WHERE name = c.name)").fetchall()
        return {r[0]: tuple(r[1:]) for r in rows}

    def checkpoint_meta(self):
        """-> {fold name: (through_rowid, made_at)} for each newest checkpoint, without loading state blobs."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, through_rowid, made_at FROM fold_checkpoints c"
                " WHERE through_rowid = (SELECT MAX(through_rowid) FROM fold_checkpoints WHERE name = c.name)").fetchall()
        return {name: (through, made) for name, through, made in rows}

    def conversation_has(self, arc, chair, rowid):
        """Whether `rowid` is one of `chair`'s Conversation events in `arc`: one primary-key probe of conv_index."""
        with self._lock:
            return self._conn.execute("SELECT 1 FROM conv_index WHERE arc = ? AND chair = ? AND event_rowid = ?",
                                      (arc, chair, int(rowid))).fetchone() is not None

    def conversation_page(self, arc, chair, limit, before=None):
        """-> (the newest `limit` of `chair`'s Conversation events in `arc` with rowid < `before` (None: any), oldest first;
        whether older ones remain): one range of the conv_index primary key joined to events, never a log walk."""
        sql = ("SELECT e.rowid, e.ts, e.arc, e.frm, e.to_json, e.kind, e.subject, e.body, e.refs_json, e.meta_json"
               " FROM conv_index c JOIN events e ON e.rowid = c.event_rowid WHERE c.arc = ? AND c.chair = ?")
        args = [arc, chair]
        if before is not None:
            sql, args = sql + " AND c.event_rowid < ?", args + [int(before)]
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY c.event_rowid DESC LIMIT ?", args + [int(limit) + 1]).fetchall()
        return [_event(r) for r in reversed(rows[:limit])], len(rows) > limit

    def jake_asks(self, arc):
        """-> (the arc's asks addressed to the owner, oldest first, {ask id: the answers that ref it, oldest first}): the Desk's inputs
        (desk._asks_to_jake's eligible set) from jake_asks and answer_refs, so the cost follows the asks to the owner, not the log."""
        cols = "e.rowid, e.ts, e.arc, e.frm, e.to_json, e.kind, e.subject, e.body, e.refs_json, e.meta_json"
        with self._lock:
            asks = self._conn.execute(
                f"SELECT {cols} FROM jake_asks j JOIN events e ON e.rowid = j.ask_rowid WHERE j.arc = ? ORDER BY j.ask_rowid",
                (arc,)).fetchall()
            answers = self._conn.execute(
                f"SELECT r.ask_rowid, {cols} FROM jake_asks j JOIN answer_refs r ON r.ask_rowid = j.ask_rowid"
                " JOIN events e ON e.rowid = r.answer_rowid WHERE j.arc = ? ORDER BY r.answer_rowid", (arc,)).fetchall()
        by_ask = {}
        for row in answers:
            by_ask.setdefault(f"room:{row[0]}", []).append(_event(row[1:]))
        return [_event(r) for r in asks], by_ask

    def jake_asks_all(self):
        """-> (EVERY ask addressed to the owner, any arc and arc NULL, oldest first, {ask id: its answers, oldest first}): jake_asks
        without its arc filter, the all-arc read the Desk fold's cross-check needs (retag and the Desk gate read every arc).
        It materializes the whole history, and is the Desk's open set when the fold cannot serve (desk.open_set) and the fold's throttled
        cross-check. It runs on the cold-read connection and lock (orch#177, like `_events`), so the two SELECTs never hold `_lock`
        against writers. Both run in one read transaction, so they share one WAL snapshot: an answer can never be missing for an ask,
        or the reverse, because a commit landed between them. The transaction closes on every exit before the lock is released."""
        cols = "e.rowid, e.ts, e.arc, e.frm, e.to_json, e.kind, e.subject, e.body, e.refs_json, e.meta_json"
        with self._read_lock:
            self._read_conn.execute("BEGIN")
            try:
                asks = self._read_conn.execute(
                    f"SELECT {cols} FROM jake_asks j JOIN events e ON e.rowid = j.ask_rowid ORDER BY j.ask_rowid").fetchall()
                answers = self._read_conn.execute(
                    f"SELECT r.ask_rowid, {cols} FROM jake_asks j JOIN answer_refs r ON r.ask_rowid = j.ask_rowid"
                    " JOIN events e ON e.rowid = r.answer_rowid ORDER BY r.answer_rowid").fetchall()
            finally:
                if self._read_conn.in_transaction:
                    self._read_conn.execute("ROLLBACK")
        by_ask = {}
        for row in answers:
            by_ask.setdefault(f"room:{row[0]}", []).append(_event(row[1:]))
        return [_event(r) for r in asks], by_ask

    def desk_counts(self, arc, probe=None):
        """-> {"jake_asks": n, "answer_refs": n} for the arc: the shadow's size, two COUNTs on the two tables. They run on their own
        connection and lock (P54-50 Fix 7), shared with neither the writers nor the cold scans on `_read_lock`, so a /api/state read waits
        for neither; one read transaction, so the two share one WAL snapshot. A probe (room/scanprobe.py) is told the wait for that lock
        (`counts_acquire`) and the time under it (`counts_query`), a raise included, so a slow lap names which it was."""
        asked = got = time.perf_counter()
        try:
            with self._count_lock:
                got = time.perf_counter()
                self._count_conn.execute("BEGIN")
                try:
                    asks = self._count_conn.execute("SELECT COUNT(*) FROM jake_asks WHERE arc = ?", (arc,)).fetchone()[0]
                    refs = self._count_conn.execute(
                        "SELECT COUNT(*) FROM answer_refs r JOIN jake_asks j ON j.ask_rowid = r.ask_rowid WHERE j.arc = ?",
                        (arc,)).fetchone()[0]
                finally:
                    if self._count_conn.in_transaction:
                        self._count_conn.execute("ROLLBACK")
        finally:
            if probe is not None:
                probe.add("counts_acquire", got - asked)
                probe.add("counts_query", time.perf_counter() - got)
        return {"jake_asks": asks, "answer_refs": refs}

    # ---- L2b readers: SELECT-only, each the bounded twin of a Store read, none wired to a call site yet ---------------------
    def _events(self, sql, args):
        """These bounded readers run on the cold-read connection and lock, like get_many and span: a scan that takes seconds on a big log
        (spawn_events behind a transcript read stalled /api/approve 30+ s) never holds `_lock` against writers or approve_read. A row is
        visible once its transaction has committed, which `transact` and `append` do before they return."""
        with self._read_lock:
            return [_event(r) for r in self._read_conn.execute(sql, args).fetchall()]

    def by_kind(self, event, arc=None, floor_rowid=0, newest_n=None, chair=None):
        """The events named `event` in meta (`meta.event`, the lifecycle name), oldest first: those of `arc` (None: any arc) and
        `chair` (None: any; `meta.chair`) with rowid > `floor_rowid`, or only the newest `newest_n` of them. One range of
        events_meta_event, the Store's ("event", name)."""
        sql = f"SELECT {EVENT_COLS} FROM events WHERE {EVENT_NAME} = ? AND rowid > ?"
        args = [event, int(floor_rowid)]
        if arc is not None:
            sql, args = sql + " AND arc = ?", args + [arc]
        if chair is not None:
            sql, args = sql + " AND json_extract(meta_json, '$.chair') = ?", args + [chair]
        if newest_n is None:
            return self._events(sql + " ORDER BY rowid", args)
        return self._events(sql + " ORDER BY rowid DESC LIMIT ?", args + [int(newest_n)])[::-1]

    def max_ts_by_author(self, arc, with_arcless=True, include_system=False):
        """-> {author: the newest ts of an event it wrote} in `arc` (with the room's own arc-less events when `with_arcless`:
        seats.py counts them), system lines only when `include_system`. A GROUP BY, so a quiet author is never windowed out."""
        where = "(arc = ?" + (" OR arc IS NULL)" if with_arcless else ")") + ("" if include_system else " AND kind != 'system'")
        with self._lock:
            rows = self._conn.execute(f"SELECT frm, MAX(ts) FROM events WHERE {where} GROUP BY frm", (arc,)).fetchall()
        return dict(rows)

    def spawn_events(self, chair, session_id=None, also=()):
        """The chair's `spawn` events (all of the session's, when `session_id` is given), oldest first: the callers take the
        newest (rollout.locate) or the earliest ts (bridge.occupant_since). The event index narrows to spawns, then meta matches.
        `also` names further event kinds read with them (rollout.locate adds `occupant_candidate`: a handoff successor starts
        without a `spawn`); only that caller passes it, so every other reader still sees spawns alone."""
        marks = ", ".join(["?"] * (1 + len(also)))
        kind = f"{EVENT_NAME} IN ({marks})" if also else f"{EVENT_NAME} = 'spawn'"
        sql = f"SELECT {EVENT_COLS} FROM events WHERE {kind} AND json_extract(meta_json, '$.chair') = ?"
        args = ["spawn", *also, chair] if also else [chair]
        if session_id is not None:
            sql, args = sql + " AND json_extract(meta_json, '$.session_id') = ?", args + [session_id]
        return self._events(sql + " ORDER BY rowid", args)

    def huddle_page(self, arc, n):
        """The newest `n` of `arc`'s huddle messages (`meta.huddle`), oldest first: the Store's ("huddle", arc) tail, off events_huddle."""
        return self._events(f"SELECT {EVENT_COLS} FROM events WHERE arc = ? AND {HUDDLE_WHERE} ORDER BY rowid DESC LIMIT ?",
                            (arc, int(n)))[::-1]

    def switchboard_huddle_replies(self, arc, floor_rowid, n):
        """The newest `n` letters into `arc` after `floor_rowid` whose body opens with a cross-room huddle marker (`[huddle `) or that
        letters_in stamped with a huddle id (an unmarked reply), oldest first. One range of the primary key, so it costs the rows after
        the floor and needs no index (huddle_cross.threads)."""
        return self._events(f"SELECT {EVENT_COLS} FROM events WHERE rowid > ? AND arc = ? AND (substr(body, 1, 8) = '[huddle ' "
                            "OR json_extract(meta_json, '$.huddle_cross') IS NOT NULL) "
                            "AND json_extract(meta_json, '$.via') = 'switchboard' ORDER BY rowid DESC LIMIT ?",
                            (int(floor_rowid), arc, int(n)))[::-1]

    def mirror_files(self):
        """-> {basename: [the room events that mirror it, oldest first]} for every relay file a room event mirrors."""
        with self._lock:
            rows = self._conn.execute("SELECT filename, room_rowid FROM relay_mirrors ORDER BY filename, room_rowid").fetchall()
        out = {}
        for name, rowid in rows:
            out.setdefault(name, []).append(rowid)
        return out

    def mail_to(self, addresses, chair, floor_ts, owned_rowids=()):
        """The candidate mail for one chair, oldest first: every non-system room event whose `to` names one of `addresses`
        (the chair's literal, label, `room` and role addresses, supplied by the caller: roles resolve at read, never here), not
        written by `chair` (None: any author), with ts >= `floor_ts` (a UTC ISO string: the occupant's arrival, the named window or the carry
        floor, NEVER a recency cut), plus any `owned_rowids` (a sealed carry's set) whatever their age. A lossless superset of
        bridge.unread's Store walk: the caller still applies is_mail_for, _addressed_to and the delivered acks. No floor, no mail."""
        if not floor_ts and not owned_rowids:
            return []
        marks = lambda xs: ",".join("?" * len(xs))
        sql = (f"SELECT {EVENT_COLS} FROM events WHERE kind != 'system' {'AND frm != ?' if chair is not None else 'AND ? IS NULL'}"
               f" AND EXISTS (SELECT 1 FROM json_each(events.to_json) WHERE value IN ({marks(addresses)}))")
        found = {}
        if floor_ts:                                       # one range of events_ts; two statements, since an OR defeats it
            for ev in self._events(sql + " AND ts >= ?", [chair, *addresses, floor_ts]):
                found[ev["source"]["rowid"]] = ev
        owned = [int(r) for r in owned_rowids]
        if owned:
            for ev in self._events(sql + f" AND rowid IN ({marks(owned)})", [chair, *addresses, *owned]):
                found[ev["source"]["rowid"]] = ev
        return [found[r] for r in sorted(found)]

    def mail_from(self, author, floor_ts):
        """`author`'s non-system room events with ts >= `floor_ts`, oldest first: one range of events_ts."""
        return self._events(f"SELECT {EVENT_COLS} FROM events WHERE ts >= ? AND frm = ? AND kind != 'system' ORDER BY rowid",
                            (floor_ts, author))

    def answers_of(self, ask_id):
        """The answers that ref the room ask `ask_id` (room:<rowid>), oldest first, for any ask: one answer_refs range."""
        ask = _room_rowid(ask_id)
        if ask is None:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT e.rowid, e.ts, e.arc, e.frm, e.to_json, e.kind, e.subject, e.body, e.refs_json, e.meta_json"
                " FROM answer_refs r JOIN events e ON e.rowid = r.answer_rowid WHERE r.ask_rowid = ?"
                " ORDER BY r.answer_rowid", (ask,)).fetchall()
        return [_event(r) for r in rows]

    def since(self, rowid=0):
        """Every event after `rowid`, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT rowid, ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json"
                " FROM events WHERE rowid > ? ORDER BY rowid", (int(rowid),)).fetchall()
        return [_event(r) for r in rows]

    def since_batches(self, rowid=0, size=REPLAY_BATCH):
        """Every event after `rowid`, oldest first, as lists of at most `size` (orch#99 I1). Each batch is one bounded
        keyset SELECT (rowid > the last one given) run and fetched whole under `_lock`, which is released before the batch
        is yielded: no statement, cursor or lock outlives a yield into the caller. It is not one snapshot: a row appended
        meanwhile (this table is append-only) arrives in a later batch, in rowid order, up to the final empty read, where one
        `since` call would have stopped at its own read. With no concurrent writer the two give the same rows. A generator:
        a `size` below 1 is refused when iteration starts, not at the call."""
        size = int(size)
        if size < 1:
            raise ValueError("since_batches needs a batch size of at least 1")
        last = int(rowid)
        while True:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT rowid, ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json"
                    " FROM events WHERE rowid > ? ORDER BY rowid LIMIT ?", (last, size)).fetchall()
            if not rows:
                return
            last = rows[-1][0]
            yield [_event(r) for r in rows]

    def receipt_keys(self):
        """The delivery_receipts shadow's keys, (transport, batch_id, stage, source) each: what batches.receipt_mismatch
        compares with the legacy events."""
        with self._lock:
            return set(self._conn.execute("SELECT transport, batch_id, stage, source FROM delivery_receipts").fetchall())

    def boot_rowids(self, n=2):
        """The rowids of the last `n` daemon boot rows, oldest first: one read of the events_meta_event index."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT rowid FROM events WHERE {EVENT_NAME} = 'boot' ORDER BY rowid DESC LIMIT ?", (int(n),)).fetchall()
        return [r[0] for r in reversed(rows)]

    def lifecycle_between(self, names, after, before):
        """(rowid, meta) of every event named in `names` with after < rowid < before, in rowid order: a range of the
        events_meta_event index. `names` are the caller's constants, bound as parameters."""
        names = list(names)
        marks = ",".join("?" * len(names))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT rowid, meta_json FROM events WHERE {EVENT_NAME} IN ({marks}) AND rowid > ? AND rowid < ?"
                " ORDER BY rowid", names + [int(after), int(before)]).fetchall()
        return [(rowid, json.loads(meta)) for rowid, meta in rows]

    def hour_events(self, after=0, upto=None):
        """One ordered query for generation boundaries and finished turns: the rows with `after` < rowid <= `upto`
        (an indexed range; no `upto` is the newest), including the latest durable row id."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT rowid, ts, arc, meta_json FROM events WHERE rowid > ? AND rowid <= ? AND kind = 'system'"
                " AND json_extract(meta_json, '$.chair') IS NOT NULL ORDER BY rowid",
                (int(after), int(upto) if upto is not None else 2 ** 62)
            ).fetchall()
        return [(rowid, ts, arc, json.loads(meta)) for rowid, ts, arc, meta in rows]

    def turn_events(self, upto):
        """P54-3e: (rowid, ts, arc, kind, meta) of every `turn` event up to `upto`, whatever its kind, arc or chair: the rows
        hour_events may leave out, for the Codex census. The events_meta_event index serves it; it runs on the cold-read connection and
        lock like span, so a long read never holds `_lock` against writers."""
        with self._read_lock:
            rows = self._read_conn.execute(
                f"SELECT rowid, ts, arc, kind, meta_json FROM events WHERE {EVENT_NAME} = 'turn' AND rowid <= ? ORDER BY rowid",
                (int(upto),)).fetchall()
        out = []
        for rowid, ts, arc, kind, raw in rows:
            meta = json.loads(raw)
            if isinstance(meta, dict):
                out.append((rowid, ts, arc, kind, meta))
        return out

    def head(self):
        """The newest rowid, 0 for an empty log."""
        with self._lock:
            return self._conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0]

    def span(self, where, arc, lo, hi, limit, timing=None):
        """(how many, the newest `limit` of them, newest first): the events on `arc` with lo < rowid <= hi that match
        `where`, a fixed SQL clause from the caller's own constants (room/away.py), never request text. It is an unindexed
        json_extract scan (seconds once the log is big), so it runs on the cold-read connection and lock like get_many, never
        holding `_lock` against writers; the caller's `hi` is a committed rowid, so the snapshot a read sees covers it.
        P54-13b: a `timing` dict gets `wait_ms` (the wait for the cold-read lock) and `query_ms` (the two statements), whole
        milliseconds; with none, nothing changes."""
        clause = f"arc = ? AND rowid > ? AND rowid <= ? AND ({where})"
        args = (arc, int(lo), int(hi))
        asked = time.perf_counter()
        with self._read_lock:
            got = time.perf_counter()
            count = self._read_conn.execute(f"SELECT COUNT(*) FROM events WHERE {clause}", args).fetchone()[0]
            rows = self._read_conn.execute(
                "SELECT rowid, ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json"
                f" FROM events WHERE {clause} ORDER BY rowid DESC LIMIT ?", args + (int(limit),)).fetchall()
            done = time.perf_counter()
        if timing is not None:
            timing["wait_ms"], timing["query_ms"] = round((got - asked) * 1000), round((done - got) * 1000)
        return count, [_event(r) for r in rows]

    def close(self):
        with self._count_lock:
            self._count_conn.close()
        with self._read_lock:
            self._read_conn.close()
        with self._lock:
            self._conn.close()


JAKE_MAIL = None        # set by __main__ to mode.Mode.jake_mail: the owner's mail in Dormant puts the room back to Live first


def _jake_mail(store, fields):
    if JAKE_MAIL is not None and fields.get("frm") == "jake":
        try:
            JAKE_MAIL()
        except Exception as e:                             # noqa: BLE001 — a mode that will not flip never loses the owner's words
            store.set_error("mode", f"The owner's mail did not put the room back to Live: {type(e).__name__}: {e}")


def record(log, store, **fields):
    """Append to the durable log AND publish into the live stream. The one way a room event is made."""
    _jake_mail(store, fields)
    ev = log.append(**fields)
    store.upsert_event(ev)
    return ev


def take_inbound(log, store, source, delivery_id, **fields):
    """`record` for a letter that may arrive more than once (a spool file redelivered after a crash, a retried delivery). The
    event and its (source, delivery_id) key commit in ONE transaction, so the log holds each letter once whatever is replayed.
    -> the event, or None when this key was already taken (nothing is recorded). `source` names who vouches for the id."""
    def work(tx):
        if tx.query("SELECT 1 FROM inbound WHERE source = ? AND delivery_id = ?", (source, delivery_id)):
            return None
        ev = tx.event(**fields)
        tx.run("INSERT INTO inbound(source, delivery_id, event_id) VALUES (?,?,?)", (source, delivery_id, ev["id"]))
        return ev
    ev = log.transact(work)
    if ev is not None:
        _jake_mail(store, fields)
        publish(log, store, ev)
    return ev


def _publish_pending(log, store, rowid, ev):
    """The one step of publication, under `log.pub_lock`. -> True when it put the event into the stream. A row not in
    `log.pending` is already published. One the Store already holds (it mutated before the notification completed) is not
    upserted again, which would reset its read state: the subscribers, some of whom may have missed it, are resynced."""
    if rowid not in log.pending:
        return False
    if ev is not None:
        if store.known(ev["id"]):                          # known, hot or evicted: it was published already
            store.resync_all()
        else:
            store.upsert_event(ev)                         # a failure here leaves the row pending
    log.pending.discard(rowid)
    return ev is not None


def publish(log, store, ev):
    """After a `transact` commit: put the committed event into the live stream. -> True when published. A failure is
    recorded on the store and leaves the row in `log.pending` for `catch_up`: the command stays committed (telemetry must not
    fail a say), and the row is never inserted a second time to repair the notification."""
    rowid = ev["source"]["rowid"]
    with log.pub_lock:                                     # the one publication owner: reserve, upsert, settle
        log.pending.add(rowid)
        try:
            return _publish_pending(log, store, rowid, ev)
        except Exception as e:                             # noqa: BLE001: a notification failure must not undo a commit
            store.set_error("publish", f"room:{rowid} committed but not published: {type(e).__name__}: {e}")
            return False


def catch_up(log, store):
    """Publish every committed row still pending, oldest first. -> how many. The in-memory `pending` set is the whole
    recovery state: a restart replays the log into a fresh Store, so nothing durable is needed. It runs under the same lock
    as `publish`, so two callers, or a caller and an original publish, never publish one row twice. A row that fails is
    recorded and left pending, and the rows after it still publish; the error clears once nothing is pending."""
    done = 0
    with log.pub_lock:
        for rowid in sorted(log.pending):
            try:
                done += _publish_pending(log, store, rowid, log.get(rowid))    # a primary-key read per row, never a log walk
            except Exception as e:                         # noqa: BLE001: one failing row must not hold the rest back
                store.set_error("publish", f"room:{rowid} committed but not published: {type(e).__name__}: {e}")
        if not log.pending:
            store.set_error("publish", None)
    return done


def replay(log, store):
    """On boot: put every durable room event back into the stream, in rowid order. Returns how many. It reads the log a
    batch at a time (Log.since_batches), so boot never holds a second decoded copy of the whole log beside the Store's.
    Boot only: it must run before anything in this process can write or publish (__main__ calls it on a fresh Log before
    the boot row, the relay pass, the chairs and the pollers). Its upserts take no pub_lock and `pending` is cleared after
    a read that is not a snapshot, so a live writer could see its row re-sequenced or its failed publish dropped."""
    count = 0
    for batch in log.since_batches(0, REPLAY_BATCH):
        for ev in batch:
            store.upsert_event(ev)
        count += len(batch)
    with log.pub_lock:
        log.pending.clear()                                # a fresh Store holds everything the log does
    return count
