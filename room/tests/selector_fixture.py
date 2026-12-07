"""The shared Conversation selector fixture (web/tests/fixtures/conversation_selector.json) as a real Log, for the tests that
page it. A case's room events are written at their own rowid (the number in the id), so the Log's ids are the fixture's ids, and
the Log is opened afterwards: the version-1 backfill files conv_index, the same writer a migrated daemon runs."""
import json
import pathlib
import sqlite3

from room import config, db

FIXTURE = config.REPO / "web" / "tests" / "fixtures" / "conversation_selector.json"


def cases():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


def room_events(case):
    """The case's room events in rowid order; a relay file is never a log row."""
    return sorted((e for e in case["events"] if e["id"].startswith("room:")), key=lambda e: int(e["id"][5:]))


def log_of(events, path):
    """A Log at `path` holding `events` (dicts in the fixture's shape) at their own rowids, indexed by the backfill."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(str(path), isolation_level=None)
    for stmt in db.SCHEMA:
        raw.execute(stmt)
    for e in sorted(events, key=lambda e: int(e["id"][5:])):
        raw.execute("INSERT INTO events(rowid, ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json)"
                    " VALUES (?, '2026-10-03T00:00:00Z', ?, ?, ?, ?, ?, ?, '[]', ?)",
                    (int(e["id"][5:]), e["arc"], e["from"], json.dumps(e["to"]), e["kind"], e.get("subject", ""),
                     e.get("body", ""), json.dumps(e.get("meta") or {})))
    raw.close()
    return db.Log(path)
