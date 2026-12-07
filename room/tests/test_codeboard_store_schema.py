"""The Code Map tables, against temporary databases. Never state\\room.db."""
import io
import json
import pathlib
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
import unittest.mock

from room import codeboard_store_schema as schema
from room import db

REPO = pathlib.Path(__file__).resolve().parents[2]
PRIOR = "ebfaf0af051ed75ff95d31b397a530f6469b1b0a"       # the last commit before the Code Map tables existed
GLOBAL = ("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'codeboard%'"
          " AND name NOT LIKE 'sqlite_%' ORDER BY type, name")

# Run by the PRIOR commit's own room package, in its own process: open, replay, write.
PRIOR_READER = """
import json, pathlib, sys
sys.path.insert(0, sys.argv[1])
from room import db
from room.store import Store
assert pathlib.Path(db.__file__).is_relative_to(sys.argv[1]), db.__file__
log = db.Log(pathlib.Path(sys.argv[2]))
replayed = db.replay(log, Store())
wrote = log.append(frm="prior", to="oc", kind="say", body="written by the prior reader", arc="HARNESS_tsar")
log.close()
print(json.dumps({"replayed": replayed, "wrote": wrote["source"]["rowid"]}))
"""


class SchemaCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.path = self.dir / "state" / "room.db"
        self.log = db.Log(self.path)

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def sql(self, statement, args=()):
        return self.log.transact(lambda tx: tx.query(statement, args))

    def seed(self):
        """One board, its first version and the event that made it, in one transaction."""
        def work(tx):
            ev = tx.event(frm="engi", to="room", kind="system", body="board created", arc="HARNESS_tsar",
                          meta={"event": "codeboard_created", "board_id": "b1"})
            tx.run("INSERT INTO codeboard_boards(board_id, arc, repo, version, title, target)"
                   " VALUES ('b1', 'HARNESS_tsar', 'tsar', 1, 'A board', 'plan')")
            tx.run("INSERT INTO codeboard_versions(board_id, version, doc_json, changed_json, actor, event_rowid,"
                   " created_at) VALUES ('b1', 1, '{\"title\":\"A board\"}', '[\"b1\"]', 'engi', ?, 'x')",
                   (ev["source"]["rowid"],))
        self.log.transact(work)


class Apply(SchemaCase):
    def test_adds_only_its_own_objects_and_is_safe_to_repeat(self):
        before = (self.sql(GLOBAL), self.sql("SELECT version FROM schema_migrations ORDER BY version"))
        schema.apply(self.log)
        schema.apply(self.log)
        self.assertEqual((self.sql(GLOBAL), self.sql("SELECT version FROM schema_migrations ORDER BY version")), before)
        self.assertEqual(self.sql("SELECT version FROM codeboard_schema ORDER BY version"),
                         [(v,) for v in range(1, schema.VERSION + 1)])

    def test_a_file_at_the_first_version_gains_the_later_tables_and_keeps_its_boards(self):
        with unittest.mock.patch.multiple(schema, STEPS=schema.STEPS[:1], VERSION=1):
            schema.apply(self.log)
        self.seed()
        schema.apply(self.log)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM codeboard_shares"), [(0,)])
        self.assertEqual(self.sql("SELECT board_id FROM codeboard_boards"), [("b1",)])

    def test_a_file_at_the_second_version_gains_discussions_that_cannot_be_rewritten(self):
        with unittest.mock.patch.multiple(schema, STEPS=schema.STEPS[:2], VERSION=2):
            schema.apply(self.log)
        self.seed()
        schema.apply(self.log)
        self.assertEqual(self.sql("SELECT board_id FROM codeboard_boards"), [("b1",)])
        self.log.transact(lambda tx: tx.run(
            "INSERT INTO codeboard_discussions VALUES ('d1', 'HARNESS_tsar', 'b1', 1, 'engi', '{}', 'why', 1, 'jake', 'x')"))
        for statement in ("UPDATE codeboard_discussions SET text = 'x'", "DELETE FROM codeboard_discussions"):
            with self.assertRaises(sqlite3.IntegrityError) as e:
                self.log.transact(lambda tx: tx.run(statement))
            self.assertIn("append-only", str(e.exception))

    def test_a_newer_feature_version_is_refused_by_name(self):
        schema.apply(self.log)
        self.log.transact(lambda tx: tx.run("INSERT INTO codeboard_schema VALUES (?, 'x')", (schema.VERSION + 1,)))
        with self.assertRaises(db.LogError) as e:
            schema.apply(self.log)
        self.assertIn(f"Code Map schema version {schema.VERSION + 1}", str(e.exception))

    def test_a_stored_version_cannot_be_changed_or_removed(self):
        schema.apply(self.log)
        self.seed()
        for statement in ("UPDATE codeboard_versions SET doc_json = '{}'", "DELETE FROM codeboard_versions"):
            with self.assertRaises(sqlite3.IntegrityError) as e:
                self.log.transact(lambda tx: tx.run(statement))
            self.assertIn("append-only", str(e.exception))
        self.assertEqual(self.sql("SELECT doc_json FROM codeboard_versions"), [('{"title":"A board"}',)])


class PriorReader(SchemaCase):
    def test_the_binary_before_opens_replays_and_writes_and_the_boards_survive(self):
        if subprocess.run(["git", "-C", str(REPO), "cat-file", "-e", f"{PRIOR}^{{commit}}"],
                          capture_output=True).returncode:
            self.skipTest(f"the prior commit {PRIOR} is not in the repository at {REPO}")
        schema.apply(self.log)
        self.seed()
        self.log.close()
        archive = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", PRIOR, "room"],
                                 capture_output=True, check=True).stdout
        prior = self.dir / "prior"
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(prior, filter="data")
        self.assertFalse((prior / "room" / "codeboard_store_schema.py").exists())
        # -E, not -I: no PYTHONPATH can supply another room package, and the user site (tzdata) stays importable.
        ran = subprocess.run([sys.executable, "-E", "-c", PRIOR_READER, str(prior), str(self.path)],
                             capture_output=True, text=True, cwd=self.dir)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(json.loads(ran.stdout), {"replayed": 1, "wrote": 2})

        self.log = db.Log(self.path)
        schema.apply(self.log)
        self.assertEqual(self.sql("SELECT b.title, v.doc_json, v.event_rowid FROM codeboard_boards b"
                                  " JOIN codeboard_versions v ON v.board_id = b.board_id AND v.version = b.version"),
                         [("A board", '{"title":"A board"}', 1)])
        self.assertEqual([e["body"] for e in self.log.since(0)], ["board created", "written by the prior reader"])


if __name__ == "__main__":
    unittest.main()
