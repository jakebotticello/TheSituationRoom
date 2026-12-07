"""Cold storage for the old `ran` rows of room.db, run OFFLINE (orch#163; REV 671364, orch 671390).

`ran` is a leaf telemetry event: approve.py writes one beside an escalated approval, and no fold or reader asks for it by name
(canon: _scratch/engi4/orch163_archive_design.md section 9). This command moves the ones older than a cutoff out of the live log:

  1. VACUUM INTO a complete copy of room.db, zip it, unzip it and compare hash and row count: that zip is the cold storage.
  2. Prove, on that copy, that the log read without those rows builds the same folds and indexes as the log read whole
     (`equivalence`), and that deleting them and restoring them from the zip gives back the same rows (`rehearse`).
  3. In the live db, in ONE transaction: drop `events_no_delete`, delete exactly those rows, write one `archive_cold` marker row,
     recreate the trigger from its own stored SQL and check it is byte-identical. Then integrity_check, a row count, VACUUM.

A `ran` row that something refers to stays: a side table row, or the refs_json of a row that itself stays, names it (and, to a
fixed point, a kept `ran` row keeps the `ran` rows it cites). The plan lists the kept ids and the marker counts them.

The default is a plan: it reads room.db read-only and writes nothing. `--rehearse` adds steps 1-2 in a work directory;
`--execute` runs 1-3. The owner runs it in a stopped window, never a chair: no chair reads state\\. The daemon must be stopped, and
the runbook is what proves it (disable the repeating TSaRRoom task first, stop the daemon, verify no daemon process is booting
or serving and the port is free, keep the task disabled through the run). The port is probed at the start and once more just
before the delete, as a backstop only: it cannot see a daemon that has not bound its port yet. Free space is checked up front
(5 x the db for the work copies, 2 x on the db's own volume for VACUUM: a conservative estimate, not a guarantee) and again before
each large copy and before VACUUM. Another event name is a separate slice with its own equivalence proof.

    python -m room.archive_cold --db <room.db> --work <dir> --cold-dir <dir> [--rehearse | --execute]
    python -m room.archive_cold --db <room.db> --restore <cold zip> --work <dir>
"""
import argparse
import contextlib
import datetime
import hashlib
import json
import pathlib
import shutil
import socket
import sqlite3
import sys
import zipfile

from . import db, eviction
from .dbmeasure import PAYLOAD
from .foldcodec import canon as _canon
from .store import Store, utc_now

EVENT = "ran"
MARKER = "archive_cold"
KEEP_DAYS, KEEP_ROWS = 14, 50000      # nothing newer than both moves
WORK_COPIES, LIVE_COPIES = 5, 2       # a conservative estimate in multiples of the db (+ wal): cold, unzipped, equivalence,
                                      # rehearsal and the zip in --work; VACUUM's rewrite and its file on the db's volume
CHUNK = 500
KEPT_SHOWN = 50                       # kept ids named in the plan
# (table, column): event rowids a side table points at, and the 'room:<rowid>' ids it spells as text.
SIDE_ROWID = (("commands", "event_rowid"), ("delivery_outbox", "event_rowid"), ("conv_index", "event_rowid"),
              ("jake_asks", "ask_rowid"), ("answer_refs", "ask_rowid"), ("answer_refs", "answer_rowid"),
              ("relay_mirrors", "room_rowid"), ("phase_rulings", "event_rowid"))
SIDE_ID = (("approval_calls", "final_event_id"), ("approval_overrules", "issue_event_id"),
           ("approval_overrules", "consumed_event_id"), ("inbound", "event_id"))
SELECT_RAN = f"{db.EVENT_NAME} = '{EVENT}' AND kind = 'system'"


class ColdError(RuntimeError):
    """The command refuses, naming why. Nothing in the live db has been changed when this is raised before `prune`'s commit."""


class Partial(ColdError):
    """`prune` committed and a later step failed: the rows ARE deleted. The message names the cold zip and the marker."""


def _ro(path):
    return sqlite3.connect(f"{pathlib.Path(path).resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)


def _rw(path):
    return sqlite3.connect(str(path), isolation_level=None)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _weight(path):
    """The db plus its -wal: what a copy of it costs."""
    wal = pathlib.Path(str(path) + "-wal")
    return pathlib.Path(path).stat().st_size + (wal.stat().st_size if wal.exists() else 0)


def _room_for(path, need, what):
    """Refuse by name unless `path`'s volume has `need` bytes free. Checked right before each large write; an estimate, since
    where SQLite puts its own temp files is not ours to promise."""
    free = shutil.disk_usage(path).free
    if free < need:
        raise ColdError(f"{free} bytes free on {path} for {what}; need about {need} (a conservative estimate, not a guarantee)")


def plan(conn, now, keep_days=KEEP_DAYS, keep_rows=KEEP_ROWS):
    """-> what would move: the cutoff rowid, the movable `ran` rowids at or below it and their bytes, and the `ran` rows below
    it that stay because something refers to them (`kept`). Nothing younger than the age floor or inside the newest
    `keep_rows` rows moves; the age cut is the row before the FIRST row young enough to keep, so one out-of-order ts cannot
    lift it past a young row."""
    head = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0]
    floor = (datetime.datetime.fromisoformat(now.replace("Z", "+00:00")) - datetime.timedelta(days=keep_days))
    young = conn.execute("SELECT MIN(rowid) FROM events WHERE ts >= ?", (floor.strftime("%Y-%m-%dT%H:%M:%SZ"),)).fetchone()[0]
    cutoff = max(0, min(head - keep_rows, head if young is None else young - 1))
    ids, kept = _candidates(conn, cutoff)
    total = conn.execute(f"SELECT COUNT(*), COALESCE(SUM({PAYLOAD}), 0) FROM events WHERE {SELECT_RAN}").fetchone()
    by = {}
    for labels in kept.values():
        for label in labels:
            by[label] = by.get(label, 0) + 1
    out = {"head": head, "cutoff_rowid": cutoff, "rows": len(ids), "first_rowid": ids[0] if ids else None,
           "last_rowid": ids[-1] if ids else None, "ran_rows_total": total[0], "ran_payload_bytes_total": total[1],
           "ids": ids, "kept": {"rows": len(kept), "ids": sorted(kept)[:KEPT_SHOWN], "by": by}}
    if ids:
        out["payload_bytes"] = sum(
            conn.execute(f"SELECT COALESCE(SUM({PAYLOAD}), 0) FROM events WHERE rowid IN ({','.join('?' * len(part))})", part).fetchone()[0]
            for part in (ids[i:i + CHUNK] for i in range(0, len(ids), CHUNK)))
    return out


def _candidates(conn, cutoff):
    """-> (the movable `ran` rowids at or below `cutoff`, {kept rowid: the places that refer to it}). A row something refers to
    stays, and a kept `ran` row's own refs keep the rows it cites, so this repeats until nothing more is held; a ref from a row
    that is itself going does not protect its target."""
    ids = [r for (r,) in conn.execute(f"SELECT rowid FROM events WHERE {SELECT_RAN} AND rowid <= ? ORDER BY rowid", (cutoff,))]
    kept = {}
    while ids:
        hits = _referenced(conn, ids)
        held = {i for found in hits.values() for i in found}
        if not held:
            break
        for label, found in hits.items():
            for i in found:
                kept.setdefault(i, set()).add(label)
        ids = [i for i in ids if i not in held]
    return ids, kept


def _referenced(conn, ids):
    """-> {table.column: the `ids` that column refers to}, for every side table and for refs_json of the events not in `ids`."""
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS ran_ids(id INTEGER PRIMARY KEY)")
    conn.execute("DELETE FROM ran_ids")
    conn.executemany("INSERT INTO ran_ids(id) VALUES (?)", [(i,) for i in ids])
    have = {n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    hits = {}
    for table, column in SIDE_ROWID:
        if table in have:
            hits[f"{table}.{column}"] = [r for (r,) in conn.execute(
                f"SELECT DISTINCT {column} FROM {table} WHERE {column} IN (SELECT id FROM ran_ids)")]
    for table, column in SIDE_ID:
        if table in have:
            hits[f"{table}.{column}"] = [r for (r,) in conn.execute(
                f"SELECT DISTINCT CAST(substr({column}, 6) AS INTEGER) FROM {table} WHERE {column} IN (SELECT 'room:' || id FROM ran_ids)")]
    hits["events.refs_json"] = [r for (r,) in conn.execute(
        "SELECT DISTINCT CAST(substr(j.value, 6) AS INTEGER) FROM events e, json_each(e.refs_json) j"
        " WHERE e.refs_json != '[]' AND e.rowid NOT IN (SELECT id FROM ran_ids) AND j.value IN (SELECT 'room:' || id FROM ran_ids)")]
    return {label: found for label, found in hits.items() if found}


def vacuum_into(src, cold_db):
    """A complete, compacted copy of `src`. Read-only on the source, so it works on a file nobody is writing."""
    with contextlib.closing(_ro(src)) as conn:
        conn.execute("VACUUM INTO ?", (str(cold_db),))


def zip_and_verify(cold_db, zip_path, work):
    """Zip the cold copy, unzip it somewhere else, and require the same bytes. -> {sha256 of the zip, events rows}."""
    cold_db, zip_path, work = pathlib.Path(cold_db), pathlib.Path(zip_path), pathlib.Path(work)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.write(cold_db, "room.db")
    out = work / "unzipped"
    shutil.rmtree(out, ignore_errors=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extract("room.db", out)
    if sha256(out / "room.db") != sha256(cold_db):
        raise ColdError(f"the unzipped copy of {zip_path.name} differs from the cold copy it was made from")
    with contextlib.closing(_ro(out / "room.db")) as conn:
        rows = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    return {"zip_sha256": sha256(zip_path), "events": rows, "unzipped": out / "room.db"}


def _marker_row(found, cold_name, cold_sha, cold_events, now):
    meta = {"event": MARKER, "kinds": {EVENT: found["rows"]}, "cutoff_rowid": found["cutoff_rowid"],
            "first_rowid": found["first_rowid"], "last_rowid": found["last_rowid"], "cold_file": cold_name,
            "cold_sha256": cold_sha, "cold_events": cold_events, "kept_referenced": found["kept"]["rows"],
            "restore": "python -m room.archive_cold --restore <cold zip>: INSERT with explicit rowid from the unzipped copy"}
    body = (f"archive_cold: {found['rows']} `{EVENT}` rows up to room:{found['cutoff_rowid']} (room:{found['first_rowid']}"
            f"..room:{found['last_rowid']}) are in {cold_name}; a log or rows read below that cutoff does not hold them "
            f"({found['kept']['rows']} `{EVENT}` rows there stay because something refers to them)")
    return (now, None, "room", json.dumps(["room"]), "system", "", body, "[]", json.dumps(meta, sort_keys=True))


def _unchanged(conn, found):
    """Inside prune's write lock, before anything is dropped: the log still ends where the plan saw it, and the movable rows are
    the same rows. A reference that appeared since the plan (the copy and rehearsal take time) changes that set."""
    head = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0]
    ids, _ = _candidates(conn, found["cutoff_rowid"])
    if head != found["head"] or ids != found["ids"]:
        raise ColdError(f"room.db changed since the plan (head {found['head']} -> {head}, {len(found['ids'])} -> {len(ids)} "
                        f"movable rows): nothing was deleted")


def prune(conn, found, marker):
    """Delete exactly found["ids"] and write `marker`, in ONE transaction, with the append-only trigger dropped and recreated
    from its own stored SQL. Refuses, rolling everything back, when the trigger is missing or changed by the round trip, when a
    row other than a `ran` system row would go, or when the counts do not add up."""
    ids = found["ids"]
    conn.execute("BEGIN IMMEDIATE")
    try:
        _unchanged(conn, found)
        before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'events_no_delete'").fetchone()
        if row is None:
            raise ColdError("room.db has no events_no_delete trigger: not a file this command knows")
        original = row[0]
        conn.execute("DROP TRIGGER events_no_delete")
        gone = 0
        for i in range(0, len(ids), CHUNK):
            part = ids[i:i + CHUNK]
            gone += conn.execute(f"DELETE FROM events WHERE {SELECT_RAN} AND rowid IN ({','.join('?' * len(part))})", part).rowcount
        if gone != len(ids):
            raise ColdError(f"asked to delete {len(ids)} `{EVENT}` rows and {gone} matched: nothing was deleted")
        marker_rowid = conn.execute("INSERT INTO events(ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json)"
                                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", marker).lastrowid
        conn.execute(original)
        now_sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'events_no_delete'").fetchone()
        if now_sql is None or now_sql[0] != original:
            raise ColdError("events_no_delete did not come back byte-identical: nothing was deleted")
        after = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        if after != before - len(ids) + 1:
            raise ColdError(f"row count {before} -> {after}, expected {before - len(ids) + 1}: nothing was deleted")
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return {"before": before, "after": after, "deleted": gone, "marker_rowid": marker_rowid}


def restore(conn, cold_db, found):
    """Put the rows back from an unzipped cold copy: INSERT with the explicit rowid (AUTOINCREMENT allows it; the triggers only
    stop UPDATE and DELETE). Idempotent per row, refuses a row that exists with other bytes. -> how many it inserted."""
    conn.execute("ATTACH DATABASE ? AS cold", (str(pathlib.Path(cold_db).resolve()),))     # only SELECTed from
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            put = 0
            ids = found["ids"]
            for i in range(0, len(ids), CHUNK):
                part = ids[i:i + CHUNK]
                marks = ",".join("?" * len(part))
                differ = conn.execute(
                    f"SELECT COUNT(*) FROM cold.events c JOIN main.events m ON m.rowid = c.rowid WHERE c.rowid IN ({marks})"
                    " AND (m.ts, m.arc, m.frm, m.to_json, m.kind, m.subject, m.body, m.refs_json, m.meta_json)"
                    " IS NOT (c.ts, c.arc, c.frm, c.to_json, c.kind, c.subject, c.body, c.refs_json, c.meta_json)", part).fetchone()[0]
                if differ:
                    raise ColdError(f"{differ} rows already in room.db differ from the cold copy: nothing was restored")
                put += conn.execute(
                    f"INSERT INTO main.events(rowid, ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json)"
                    f" SELECT rowid, ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json FROM cold.events"
                    f" WHERE rowid IN ({marks}) AND rowid NOT IN (SELECT rowid FROM main.events)", part).rowcount
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.execute("DETACH DATABASE cold")
    return put


def rows_hash(path, skip=()):
    """sha256 over every event row in rowid order, but the rowids in `skip`: the table's content, not its file bytes."""
    h, skip = hashlib.sha256(), frozenset(skip)
    with contextlib.closing(_ro(path)) as conn:
        for row in conn.execute("SELECT rowid, ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json"
                                " FROM events ORDER BY rowid"):
            if row[0] not in skip:
                h.update(json.dumps(row).encode("utf-8"))
    return h.hexdigest()


class _Without:
    """A Log that replays without `skip` rowids: the log as it would read had those rows never been written."""

    def __init__(self, log, skip):
        self._log, self._skip = log, frozenset(skip)

    def __getattr__(self, name):
        return getattr(self._log, name)

    def since_batches(self, rowid=0, size=db.REPLAY_BATCH):
        for batch in self._log.since_batches(rowid, size):
            kept = [e for e in batch if e["source"]["rowid"] not in self._skip]
            if kept:
                yield kept


def signature(log, skip, hide):
    """What a reader can ask of the room after boot, as digests: every registered fold's state, every Store index but the
    `ran` bucket, and the order of the ids in the stream but the `hide` ids. The log is replayed without `skip`, through the
    room's own eviction wiring."""
    store = Store()
    eviction.register(store, log)
    db.replay(_Without(log, skip), store)
    eviction.settle(store)
    hide = frozenset(hide)
    digest = lambda x: hashlib.sha256(json.dumps(_canon(x), sort_keys=True, default=repr).encode("utf-8")).hexdigest()
    return {"folds": {name: digest({k: v for k, v in vars(state).items() if not isinstance(v, Store)})
                      for name, (_, state) in sorted(store._eager.items())},
            "index": {repr(k): digest(list(v)) for k, v in sorted(store._index.items(), key=lambda kv: repr(kv[0]))
                      if k != ("event", EVENT)},
            "stream": digest([r for r in store._spine if r not in hide])}


def equivalence(db_copy, ids):
    """The folds, indexes and stream of `db_copy` read whole against read without `ids`. `db_copy` is OPENED as a Log (which
    may file projections into it), so it must be a scratch copy. -> {} when they agree, else {part: (whole, without)}."""
    log = db.Log(pathlib.Path(db_copy))
    try:
        whole, without = signature(log, (), ids), signature(log, ids, ids)
    finally:
        log.close()
    diff = {}
    for part in ("folds", "index"):
        for name in sorted(set(whole[part]) | set(without[part])):
            if whole[part].get(name) != without[part].get(name):
                diff[f"{part}:{name}"] = (whole[part].get(name), without[part].get(name))
    if whole["stream"] != without["stream"]:
        diff["stream"] = (whole["stream"], without["stream"])
    return diff


def rehearse(cold_db, work, found, marker):
    """Everything the live run does, on scratch copies of the cold copy: the readers agree without the rows, prune then restore
    gives back the same table content, and the trigger is the same afterwards. Raises ColdError on any disagreement."""
    work = pathlib.Path(work)
    equiv, rehearsal = work / "equivalence.db", work / "rehearsal.db"
    size = pathlib.Path(cold_db).stat().st_size
    _room_for(work, size, "the equivalence copy")
    shutil.copyfile(cold_db, equiv)
    diff = equivalence(equiv, found["ids"])
    if diff:
        raise ColdError(f"the room read without these `{EVENT}` rows differs from the room read whole: {sorted(diff)}")
    _room_for(work, size, "the rehearsal copy")
    shutil.copyfile(cold_db, rehearsal)
    want = rows_hash(rehearsal)
    with contextlib.closing(_rw(rehearsal)) as conn:
        trigger = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'events_no_delete'").fetchone()
        marker_rowid = prune(conn, found, marker)["marker_rowid"]
        restore(conn, cold_db, found)
        if conn.execute("SELECT sql FROM sqlite_master WHERE name = 'events_no_delete'").fetchone() != trigger:
            raise ColdError("rehearsal: the trigger differs after prune and restore")
        try:
            conn.execute("DELETE FROM events WHERE rowid = (SELECT MIN(rowid) FROM events)")
        except sqlite3.DatabaseError:
            pass
        else:
            raise ColdError("rehearsal: events_no_delete no longer refuses a DELETE")
    if rows_hash(rehearsal, skip=(marker_rowid,)) != want:
        raise ColdError("rehearsal: the table after prune and restore is not the table before")
    for p in (equiv, rehearsal):
        for suffix in ("", "-wal", "-shm"):
            pathlib.Path(str(p) + suffix).unlink(missing_ok=True)
    return {"equivalent": True, "restored_same_rows": True}


def daemon_up(port):
    with contextlib.closing(socket.socket()) as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def run(db_path, work=None, cold_dir=None, rehearse_it=False, execute=False, now=None, port=8787, is_up=daemon_up,
        keep_days=KEEP_DAYS, keep_rows=KEEP_ROWS):
    """-> the report. Plan only unless `rehearse_it` or `execute`."""
    db_path, now = pathlib.Path(db_path), now or utc_now()
    with contextlib.closing(_ro(db_path)) as conn:
        found = plan(conn, now, keep_days, keep_rows)
    weight = _weight(db_path)
    report = {"db": str(db_path), "db_bytes": db_path.stat().st_size, "db_and_wal_bytes": weight,
              **{k: v for k, v in found.items() if k != "ids"}}
    if not (rehearse_it or execute) or not found["rows"]:
        return dict(report, mode="plan", note="no rows to move" if not found["rows"] else None)
    if work is None or (execute and cold_dir is None):
        raise ColdError("--work (and --cold-dir for --execute) are required")
    if execute and is_up(port):
        raise ColdError(f"something is listening on 127.0.0.1:{port}: the daemon must be stopped")
    work = pathlib.Path(work)
    work.mkdir(parents=True, exist_ok=True)
    same_volume = work.stat().st_dev == db_path.parent.stat().st_dev
    if same_volume:
        _room_for(work, (WORK_COPIES + LIVE_COPIES) * weight, "the work copies and the final VACUUM (one volume)")
    else:
        _room_for(work, WORK_COPIES * weight, "the work copies")
        _room_for(db_path.parent, LIVE_COPIES * weight, "the final VACUUM")
    stamp = now.replace(":", "").replace("-", "")
    cold_db = work / f"cold_{stamp}.db"
    _room_for(work, weight, "the cold copy")
    vacuum_into(db_path, cold_db)
    _room_for(work, 2 * weight, "the zip and its unzipped check copy")   # both exist at once, before either is removed
    pack = zip_and_verify(cold_db, work / f"room_cold_{stamp}.zip", work)
    with contextlib.closing(_ro(db_path)) as conn:
        live_rows = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    if pack["events"] != live_rows:
        raise ColdError(f"the cold copy holds {pack['events']} events and room.db {live_rows}")
    zip_name = f"room_cold_{stamp}_{pack['zip_sha256'][:12]}.zip"
    marker = _marker_row(found, zip_name, pack["zip_sha256"], pack["events"], now)
    report.update(mode="rehearsal", zip=zip_name, zip_sha256=pack["zip_sha256"], zip_bytes=(work / f"room_cold_{stamp}.zip").stat().st_size,
                  cold_events=pack["events"], **rehearse(cold_db, work, found, marker))
    if not execute:
        return report
    cold_dir = pathlib.Path(cold_dir)
    cold_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(work / f"room_cold_{stamp}.zip"), str(cold_dir / zip_name))
    if sha256(cold_dir / zip_name) != pack["zip_sha256"]:
        raise ColdError(f"{zip_name} changed on its way to {cold_dir}: nothing was deleted")
    if is_up(port):                              # a backstop only: it cannot see a daemon that has not bound its port yet
        raise ColdError(f"something is listening on 127.0.0.1:{port} (came up during the run): nothing was deleted")
    with contextlib.closing(_rw(db_path)) as conn:
        report["pruned"] = prune(conn, found, marker)
        step = "integrity_check"
        try:                                     # the rows are gone: whatever stops us from here on is reported as PARTIAL
            if (check := conn.execute("PRAGMA integrity_check").fetchall()) != [("ok",)]:
                raise ColdError(f"it returned {check[:3]}")
            step = "free-space check before VACUUM"
            _room_for(db_path.parent, weight, "VACUUM")
            step = "VACUUM"
            conn.execute("VACUUM")
            step = "wal_checkpoint"
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            step = "report and cleanup"
            report.update(mode="executed", db_bytes_after=db_path.stat().st_size, cold_dir=str(cold_dir))
            for p in (cold_db, work / "unzipped" / "room.db"):
                p.unlink(missing_ok=True)
        except BaseException as e:
            raise Partial(f"{report['pruned']['deleted']} `{EVENT}` rows were DELETED and the marker is room:"
                          f"{report['pruned']['marker_rowid']}; then {step} failed: {type(e).__name__}: {e}. The cold copy "
                          f"{cold_dir / zip_name} (sha256 {pack['zip_sha256']}) holds them: --restore puts them back") from e
    return report


def restore_zip(db_path, zip_path, work, port=8787, is_up=daemon_up):
    """The way back: unzip the cold copy and INSERT every `ran` row it holds that room.db lacks, by explicit rowid. Only a zip
    whose sha256 is the one an `archive_cold` marker in room.db names: any other file is refused before anything is written."""
    if is_up(port):
        raise ColdError(f"something is listening on 127.0.0.1:{port}: the daemon must be stopped")
    with contextlib.closing(_ro(db_path)) as conn:
        named = {json.loads(m).get("cold_sha256")
                 for (m,) in conn.execute(f"SELECT meta_json FROM events WHERE {db.EVENT_NAME} = '{MARKER}'")}
    if sha256(zip_path) not in named:
        raise ColdError(f"{zip_path} is not the cold copy of any archive_cold marker in {db_path}: nothing was restored")
    work = pathlib.Path(work)
    work.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extract("room.db", work / "restore")
    cold_db = work / "restore" / "room.db"
    with contextlib.closing(_ro(cold_db)) as conn:
        ids = [r for (r,) in conn.execute(f"SELECT rowid FROM events WHERE {SELECT_RAN} ORDER BY rowid")]
    with contextlib.closing(_rw(db_path)) as conn:
        put = restore(conn, cold_db, {"ids": ids})
    cold_db.unlink()
    return {"restored": put, "in_cold_copy": len(ids)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--work")
    ap.add_argument("--cold-dir")
    ap.add_argument("--rehearse", action="store_true")
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--restore")
    ap.add_argument("--port", type=int, default=8787)
    args = ap.parse_args(argv)
    try:
        if args.restore:
            if not args.work:
                raise ColdError("--restore needs --work")
            out = restore_zip(args.db, args.restore, args.work, port=args.port)
        else:
            out = run(args.db, args.work, args.cold_dir, args.rehearse, args.execute, port=args.port)
    except Partial as e:
        print(f"PARTIAL (rows are deleted): {e}", file=sys.stderr)
        return 3
    except ColdError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
