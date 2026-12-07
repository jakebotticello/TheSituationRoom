"""Durable attempt and outbox transactions, owned by the broker. Authority lives in grants.py, never here."""
import json
import secrets
import sqlite3
import threading
import time

from .policy import Refused

# Columns the 24 h grant model pins on an attempt; an audit.db from the 12 h session model gains them in place.
READS_KEPT = 1000
PINS = ("grant_id", "owner", "account", "workspace", "directory_id", "registry_digest", "ref", "expect")


class Store:
    def __init__(self, path, now=time.monotonic, utc=time.time):
        self.now, self.utc = now, utc
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS attempts (
                id TEXT PRIMARY KEY, room TEXT, repo TEXT, oid TEXT, actor TEXT,
                admitted REAL, dispatched REAL, completed REAL, result TEXT);
            CREATE TABLE IF NOT EXISTS outbox (
                id TEXT PRIMARY KEY, attempt TEXT, sink TEXT, body TEXT, receipt TEXT);
            CREATE TABLE IF NOT EXISTS reads (
                id INTEGER PRIMARY KEY AUTOINCREMENT, room TEXT, repo TEXT, ref TEXT, actor TEXT, at REAL, status TEXT, oid TEXT, reason TEXT);
        """)
        have = {row["name"] for row in self.db.execute("PRAGMA table_info(attempts)")}
        with self.db:
            for column in PINS:
                if column not in have:
                    self.db.execute("ALTER TABLE attempts ADD COLUMN " + column + " TEXT")

        have_outbox = {row["name"] for row in self.db.execute("PRAGMA table_info(outbox)")}
        if "delivery_error" not in have_outbox:
            with self.db:
                self.db.execute("ALTER TABLE outbox ADD COLUMN delivery_error TEXT")
        # A failed prompt edit is tried once more per open; a refusal marks it again (P36-67).
        with self.db:
            self.db.execute("UPDATE outbox SET delivery_error=NULL WHERE sink='prompt' AND receipt IS NULL")

    def close(self):
        self.db.close()

    @staticmethod
    def _bounded(body, actor):
        """(owner/repo or None, bounded actor): only syntactically bounded identifiers survive into audit, never raw invalid inputs."""
        from .policy import DEST
        body = body if isinstance(body, dict) else {}
        owner, repo = (body.get(key) for key in ("owner", "repo"))
        both = all(isinstance(v, str) and DEST.fullmatch(v) for v in (owner, repo))
        safe_actor = {k: v for k, v in (actor if isinstance(actor, dict) else {}).items() if k in ("chair", "generation", "session")
                      and (type(v) is int or isinstance(v, str) and len(v) <= 128)}
        return (owner + "/" + repo).lower() if both else None, safe_actor

    def begin(self, room, body, actor):
        attempt = secrets.token_hex(16)
        body = body if isinstance(body, dict) else {}
        from .policy import OID
        repo, safe_actor = self._bounded(body, actor)
        commit = body.get("commit_oid")
        commit = commit if isinstance(commit, str) and OID.fullmatch(commit) else None
        with self.lock, self.db:
            self.db.execute("INSERT INTO attempts(id,room,repo,oid,actor,admitted) VALUES(?,?,?,?,?,?)",
                            (attempt, room, repo, commit, json.dumps(safe_actor), self.utc()))
        return attempt

    def pin(self, attempt, grant, scope, digest, ref=None, expect=None):
        """The exact destination, directory identity, ref and expectation this attempt was admitted on. The digest is audit data only."""
        with self.lock, self.db:
            self.db.execute("UPDATE attempts SET grant_id=?, owner=?, account=?, workspace=?, directory_id=?, registry_digest=?, ref=?, expect=? WHERE id=?",
                            (grant, scope.owner, scope.account, scope.workspace, json.dumps(list(scope.directory_id)),
                             digest, ref, expect, attempt))

    def read(self, room, body, actor, status, *, oid=None, reason=None):
        """One audit row per remote head read, newest READS_KEPT kept. A read is not an attempt: no outbox row, nothing mirrored."""
        from .policy import MAIN, REF
        repo, safe_actor = self._bounded(body, actor)
        ref = body.get("ref", MAIN) if isinstance(body, dict) else None
        ref = ref if isinstance(ref, str) and REF.fullmatch(ref) else None
        with self.lock, self.db:
            self.db.execute("INSERT INTO reads(room,repo,ref,actor,at,status,oid,reason) VALUES(?,?,?,?,?,?,?,?)",
                            (room, repo, ref, json.dumps(safe_actor), self.utc(), status, oid, reason))
            self.db.execute("DELETE FROM reads WHERE id <= (SELECT MAX(id) FROM reads) - ?", (READS_KEPT,))

    def dispatched(self, attempt):
        with self.lock, self.db:
            self.db.execute("UPDATE attempts SET dispatched=? WHERE id=? AND result IS NULL", (self.utc(), attempt))

    def finish(self, attempt, status, reason, *, completion_state=None, **observed):
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM attempts WHERE id=?", (attempt,)).fetchone()
            if row is None:
                raise Refused("attempt absent")
            if row["result"] is not None:
                return json.loads(row["result"])
            if completion_state is not None:
                observed.update(completion_session_state=completion_state,
                                completion_revoked=completion_state in ("revoked", "not-admitted"),
                                completion_expired=completion_state == "expired")
            result = dict(attempt_id=attempt, room_id=row["room"], destination=row["repo"], commit_oid=row["oid"],
                          admitted_utc=row["admitted"], dispatched_utc=row["dispatched"], completed_utc=self.utc(),
                          status=status, reason=reason, completed=True, **observed)
            encoded = json.dumps(result, sort_keys=True)
            self.db.execute("UPDATE attempts SET result=?,completed=? WHERE id=?", (encoded, result["completed_utc"], attempt))
            for sink in ("room",) if status in ("accepted", "up-to-date") else ("room", "phone"):    # a success texts nothing
                self.db.execute("INSERT INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)", (attempt + ":" + sink, attempt, sink, encoded))
            return result

    def unfinished(self):
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM attempts WHERE result IS NULL")]

    def terminal(self, attempt):
        """True only for an attempt held here with a recorded result."""
        with self.lock:
            return self.db.execute("SELECT 1 FROM attempts WHERE id=? AND result IS NOT NULL", (attempt,)).fetchone() is not None

    def outbox(self):
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM outbox WHERE receipt IS NULL AND delivery_error IS NULL ORDER BY rowid")]

    def prompt_edit_failed(self, event):
        with self.lock, self.db:
            self.db.execute("UPDATE outbox SET delivery_error='prompt_edit_failed' "
                            "WHERE id=? AND sink='prompt' AND receipt IS NULL", (event,))

    def prompt_error(self, room):
        with self.lock:
            row = self.db.execute("SELECT 1 FROM outbox WHERE sink='prompt' AND receipt IS NULL "
                                  "AND delivery_error IS NOT NULL AND json_extract(body,'$.room_id')=? LIMIT 1",
                                  (room,)).fetchone()
        return "approval message edit failed; the decision stands" if row else None

    def ack(self, event, receipt):
        if not isinstance(receipt, str) or not receipt:
            raise Refused("mirror needs stored receipt")
        with self.lock, self.db:
            self.db.execute("UPDATE outbox SET receipt=? WHERE id=? AND receipt IS NULL", (receipt, event))
