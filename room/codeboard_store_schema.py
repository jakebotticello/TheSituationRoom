"""P52-2: the Code Map's tables in room.db. Additive and versioned on their own, in codeboard_schema: the room's
schema_migrations, db.SCHEMA_VERSION and existing tables are not touched, so the binary before this one opens, replays
and writes the same file unchanged.

    codeboard_store_schema.apply(log)      # create or confirm, in one transaction

A board version is immutable (triggers), and nothing here is ever purged: Trash is a flag on the board row."""
from . import db
from .store import utc_now

VERSION_1 = (
    # One row per board: what a catalog lists without parsing a document. `version` is the current one; relations
    # carry their own version, since they are not part of a document.
    """CREATE TABLE codeboard_boards(
         board_id          TEXT PRIMARY KEY,
         arc               TEXT NOT NULL,
         repo              TEXT NOT NULL,
         version           INTEGER NOT NULL,
         title             TEXT NOT NULL,
         target            TEXT NOT NULL,
         trashed           INTEGER NOT NULL DEFAULT 0 CHECK(trashed IN (0,1)),
         relations_version INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX codeboard_boards_arc ON codeboard_boards(arc)",
    """CREATE TABLE codeboard_versions(
         board_id     TEXT NOT NULL,
         version      INTEGER NOT NULL,
         doc_json     TEXT NOT NULL,
         changed_json TEXT NOT NULL,
         actor        TEXT NOT NULL,
         event_rowid  INTEGER NOT NULL,
         created_at   TEXT NOT NULL,
         PRIMARY KEY(board_id, version))""",
    """CREATE TRIGGER codeboard_versions_no_update BEFORE UPDATE ON codeboard_versions
         BEGIN SELECT RAISE(ABORT, 'codeboard_versions is append-only: UPDATE refused'); END""",
    """CREATE TRIGGER codeboard_versions_no_delete BEFORE DELETE ON codeboard_versions
         BEGIN SELECT RAISE(ABORT, 'codeboard_versions is append-only: DELETE refused'); END""",
    # An accepted request's result: a retry gets it back; the same id with another payload is a conflict.
    """CREATE TABLE codeboard_requests(
         actor          TEXT NOT NULL,
         request_id     TEXT NOT NULL,
         payload_sha256 TEXT NOT NULL,
         result_json    TEXT NOT NULL,
         PRIMARY KEY(actor, request_id)) WITHOUT ROWID""",
    # A human's short edit lease on one block. expires_at is epoch seconds.
    """CREATE TABLE codeboard_leases(
         board_id   TEXT NOT NULL,
         block_id   TEXT NOT NULL,
         holder     TEXT NOT NULL,
         expires_at REAL NOT NULL,
         PRIMARY KEY(board_id, block_id)) WITHOUT ROWID""",
    # Catalog state, not document content: plan parentage and dependencies between boards.
    """CREATE TABLE codeboard_relations(
         board_id TEXT NOT NULL,
         relation TEXT NOT NULL,
         other_id TEXT NOT NULL,
         PRIMARY KEY(board_id, relation, other_id)) WITHOUT ROWID""",
    # A viewed mark, with the board version and comparison it covers. hunk '' marks the whole path.
    """CREATE TABLE codeboard_viewed(
         board_id   TEXT NOT NULL,
         viewer     TEXT NOT NULL,
         version    INTEGER NOT NULL,
         comparison TEXT NOT NULL,
         path       TEXT NOT NULL,
         hunk       TEXT NOT NULL,
         PRIMARY KEY(board_id, viewer, version, comparison, path, hunk)) WITHOUT ROWID""",
    # The newest version of a board each reader has opened: what "unread" is measured against.
    """CREATE TABLE codeboard_seen(
         board_id TEXT NOT NULL,
         viewer   TEXT NOT NULL,
         version  INTEGER NOT NULL,
         PRIMARY KEY(board_id, viewer)) WITHOUT ROWID""",
    # A captured working snapshot: its content manifest, and the bytes the repository may not keep.
    """CREATE TABLE codeboard_snapshots(
         snapshot_id   TEXT PRIMARY KEY,
         arc           TEXT NOT NULL,
         repo          TEXT NOT NULL,
         manifest_json TEXT NOT NULL,
         actor         TEXT NOT NULL,
         created_at    TEXT NOT NULL)""",
    """CREATE TABLE codeboard_blobs(
         sha256  TEXT PRIMARY KEY,
         content BLOB NOT NULL)""",
    # The record of an ingested asset; its bytes are the file codeboard_assets published first.
    """CREATE TABLE codeboard_assets(
         asset_id   TEXT PRIMARY KEY,
         arc        TEXT NOT NULL,
         name       TEXT NOT NULL,
         sha256     TEXT NOT NULL,
         media_type TEXT NOT NULL,
         size       INTEGER NOT NULL,
         actor      TEXT NOT NULL,
         created_at TEXT NOT NULL)""",
)

# A published share: one frozen payload, found by the sha256 of its handle. Revoking is the only change it takes.
VERSION_2 = (
    """CREATE TABLE codeboard_shares(
         share_id      TEXT PRIMARY KEY,
         arc           TEXT NOT NULL,
         board_id      TEXT NOT NULL,
         version       INTEGER NOT NULL,
         handle_sha256 TEXT NOT NULL UNIQUE,
         payload       BLOB NOT NULL,
         revoked       INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0,1)),
         actor         TEXT NOT NULL,
         created_at    TEXT NOT NULL)""",
    "CREATE INDEX codeboard_shares_board ON codeboard_shares(arc, board_id)",
    """CREATE TRIGGER codeboard_shares_frozen BEFORE UPDATE OF
         share_id, arc, board_id, version, handle_sha256, payload, actor, created_at ON codeboard_shares
         BEGIN SELECT RAISE(ABORT, 'codeboard_shares is frozen: only revoked changes'); END""",
    """CREATE TRIGGER codeboard_shares_no_delete BEFORE DELETE ON codeboard_shares
         BEGIN SELECT RAISE(ABORT, 'codeboard_shares is frozen: DELETE refused'); END""",
)

# A question asked about one board version: the room event that carried it to its destination, and what was asked about.
VERSION_3 = (
    """CREATE TABLE codeboard_discussions(
         discussion_id TEXT PRIMARY KEY,
         arc           TEXT NOT NULL,
         board_id      TEXT NOT NULL,
         version       INTEGER NOT NULL,
         destination   TEXT NOT NULL,
         context_json  TEXT NOT NULL,
         text          TEXT NOT NULL,
         event_rowid   INTEGER NOT NULL,
         actor         TEXT NOT NULL,
         created_at    TEXT NOT NULL)""",
    "CREATE INDEX codeboard_discussions_board ON codeboard_discussions(arc, board_id)",
    """CREATE TRIGGER codeboard_discussions_no_update BEFORE UPDATE ON codeboard_discussions
         BEGIN SELECT RAISE(ABORT, 'codeboard_discussions is append-only: UPDATE refused'); END""",
    """CREATE TRIGGER codeboard_discussions_no_delete BEFORE DELETE ON codeboard_discussions
         BEGIN SELECT RAISE(ABORT, 'codeboard_discussions is append-only: DELETE refused'); END""",
)

STEPS = (VERSION_1, VERSION_2, VERSION_3)
VERSION = len(STEPS)


def apply(log):
    """Create the tables, or confirm they are there. One transaction: a failure leaves none of them. A file a newer
    Code Map wrote is refused by name; the room's own opening of that file is not affected."""
    def work(tx):
        tx.run("CREATE TABLE IF NOT EXISTS codeboard_schema(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        have = tx.query("SELECT COALESCE(MAX(version), 0) FROM codeboard_schema")[0][0]
        if have > VERSION:
            raise db.LogError(f"room.db holds Code Map schema version {have}; this code knows up to {VERSION}. "
                              "Refusing to use it")
        for version, statements in enumerate(STEPS[have:], have + 1):
            for statement in statements:
                tx.run(statement)
            tx.run("INSERT INTO codeboard_schema(version, applied_at) VALUES (?, ?)", (version, utc_now()))

    log.transact(work)
