"""A one-shot, read-only measurement of room.db (orch#163 step 1): what the log weighs, by event name and kind.

It answers "what would an archive free" from numbers instead of the code's comments. It runs on its OWN read-only connection
(`mode=ro`), never on `Log._lock`, so a writer is never blocked by it. A second connection still spends CPU and I/O and a
read transaction pins the WAL, so the scan runs under a DEADLINE (a progress handler aborts it), at most one at a time, and
its transaction is closed the moment it ends. An aborted or failed scan says so (`complete` False, `error`), and returns the
sections it finished. Bytes are the payload sum of the row's text columns (SQLite's dbstat is not compiled into this build), so
on-disk size per kind is an estimate: the file totals are exact.
"""
import sqlite3
import threading
import time

BUDGET_S = 30            # the scan's deadline
CACHE_S = 300            # a finished answer is served again for this long, so a repeat call costs nothing
COOLDOWN_S = 120         # after an incomplete scan the same answer is served for this long: no second 30 s attempt at once
PROGRESS_EVERY = 20000   # SQLite VM steps between deadline checks
TOP = 80                 # (event, kind) rows returned, heaviest first; the rest are summed into `omitted`
TABLES = ("commands", "delivery_outbox", "delivery_receipts", "conv_index", "jake_asks", "answer_refs", "relay_mirrors",
          "approval_calls", "approval_overrules", "phase_defs", "phase_items", "phase_rulings", "inbound")
PAYLOAD = ("length(CAST(subject AS BLOB)) + length(CAST(body AS BLOB)) + length(CAST(to_json AS BLOB))"
           " + length(CAST(refs_json AS BLOB)) + length(CAST(meta_json AS BLOB))")

_lock = threading.Lock()
_cache = {}              # path -> (finished at monotonic, result)
_failed = {}             # path -> (ended at monotonic, the incomplete result)


class Busy(RuntimeError):
    """A measurement is already running: the caller is told, and starts no second scan."""


def _scan(path, budget_s, clock):
    out = {"complete": False, "error": None, "budget_s": budget_s, "file": None, "totals": None, "by_event": None,
           "omitted": None, "tables": None}
    started = clock()
    deadline = started + budget_s
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1, isolation_level=None)
    except sqlite3.Error as e:
        out["error"] = f"open: {type(e).__name__}: {e}"
        return out
    conn.set_progress_handler(lambda: 1 if clock() > deadline else 0, PROGRESS_EVERY)
    try:
        conn.execute("BEGIN")                       # one snapshot for every section; closed in the finally below
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
        free = conn.execute("PRAGMA freelist_count").fetchone()[0]
        wal = path.with_name(path.name + "-wal")
        out["file"] = {"db_bytes": pages * page_size, "page_size": page_size, "pages": pages, "freelist_pages": free,
                       "wal_bytes": wal.stat().st_size if wal.exists() else 0}
        groups = conn.execute(                      # the ONE pass over events: the totals below are summed from these rows
            f"SELECT json_extract(meta_json, '$.event'), kind, COUNT(*), SUM({PAYLOAD}), MIN(rowid), MAX(rowid), MIN(ts), MAX(ts)"
            " FROM events GROUP BY 1, 2 ORDER BY 4 DESC").fetchall()
        out["totals"] = {"rows": sum(g[2] for g in groups), "payload_bytes": sum(g[3] for g in groups),
                         "min_rowid": min((g[4] for g in groups), default=None),
                         "max_rowid": max((g[5] for g in groups), default=None)}
        keys = ("event", "kind", "rows", "payload_bytes", "min_rowid", "max_rowid", "min_ts", "max_ts")
        out["by_event"] = [dict(zip(keys, g)) for g in groups[:TOP]]
        rest = groups[TOP:]
        out["omitted"] = {"groups": len(rest), "rows": sum(g[2] for g in rest), "payload_bytes": sum(g[3] for g in rest)}
        out["tables"] = {}
        for name in TABLES:
            try:
                out["tables"][name] = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            except sqlite3.OperationalError as e:
                if "interrupted" in str(e):
                    raise
                out["tables"][name] = None          # the table does not exist in this file
        out["complete"] = True
    except sqlite3.OperationalError as e:
        out["error"] = "deadline: the scan was aborted at its budget" if "interrupted" in str(e) else f"{type(e).__name__}: {e}"
    except (sqlite3.Error, OSError) as e:
        out["error"] = f"{type(e).__name__}: {e}"
    finally:
        conn.close()                                # ends the read transaction: the WAL is not held past the scan
    out["elapsed_s"] = round(clock() - started, 3)
    return out


def read(path, budget_s=BUDGET_S, clock=time.monotonic, cache_s=CACHE_S):
    """-> the measurement of the log at `path`, or the cached one (`age_s` says how old). Raises Busy when a scan is running.
    An incomplete scan is returned but not cached; it is served again (`cooling_down_s`) for COOLDOWN_S, then the next call measures again."""
    now = clock()
    hit = _cache.get(path)
    if hit and now - hit[0] < cache_s:
        return dict(hit[1], age_s=round(now - hit[0], 1))
    bad = _failed.get(path)
    if bad and now - bad[0] < COOLDOWN_S:
        return dict(bad[1], age_s=round(now - bad[0], 1), cooling_down_s=round(COOLDOWN_S - (now - bad[0]), 1))
    if not _lock.acquire(blocking=False):
        raise Busy("a db measurement is already running; ask again when it ends")
    try:
        out = _scan(path, budget_s, clock)
        if out["complete"]:
            _cache[path] = (clock(), out)
            _failed.pop(path, None)
        else:
            _failed[path] = (clock(), out)
    finally:
        _lock.release()
    return dict(out, age_s=0.0)
