"""`/api/state.arcs[].supersede_target`, resolved by the same function the broadcast write uses, and
GET /api/phases."""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from room import config, db, mcp, phases, writes
from room.server import make_server
from room.store import Store
from room.tests.test_writes import RelayRoot, _write


class SupersedeField(RelayRoot):
    def test_field_and_write_resolve_identically(self):
        """The whole point of #18: the preview cannot disagree with what the write retires."""
        _write(self.arc / "read" / "from_jake_to_all_004.md")
        _write(self.arc / "inbox" / "from_jake_to_ccx_009.md")          # a newer Desk answer
        rows = writes.annotate_arcs([{"arc": "T_arc", "writable": True}], self.root)
        preview = rows[0]["supersede_target"]
        wrote = writes.broadcast({"arc": "T_arc", "target": "all", "body": "x", "supersedes": True})
        self.assertEqual(preview, "from_jake_to_all_004.md")
        self.assertEqual(wrote["supersedes"], preview)

    def test_null_when_only_desk_answers_or_not_writable(self):
        _write(self.arc / "inbox" / "from_jake_to_ccx_003.md")
        rows = writes.annotate_arcs([{"arc": "T_arc", "writable": True},
                                     {"arc": "T_arc", "writable": False}], self.root)
        self.assertEqual([r["supersede_target"] for r in rows], [None, None])


class Phases(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "phases.json"
        self._saved = config.PHASES
        config.PHASES = self.path
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "fixture.db")
        room = mcp.Room(self.store, self.log, "T_arc")
        self.ledger = phases.Ledger(self.log, self.store, "T_arc", pathlib.Path(self._tmp.name))
        room.phase_ledger = self.ledger
        self.srv = make_server(self.store, "t", room=room, port=0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.log.close()
        config.PHASES = self._saved
        self._tmp.cleanup()

    def get(self):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{self.port}/api/phases", headers={"X-Room-Token": "t"})) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_db_is_authority_even_when_export_deleted_or_corrupt(self):
        from room.tests.test_phases import fixture
        source, mapping = fixture()
        self.ledger.import_data(source, mapping, {"sha256": "fixture"}, "oc", 1)
        for raw in (b"{not json", None):
            if raw is not None:
                self.path.write_bytes(raw)
            elif self.path.exists():
                self.path.unlink()
            status, body = self.get()
            self.assertEqual(status, 200)
            view = json.loads(body)
            self.assertEqual(view["phases"], source["phases"])
            self.assertEqual(view["version"], 1)
            self.assertEqual(view["export"]["status"], "pending")

    def test_broken_or_missing_fails_loud(self):
        self.path.write_text("{not json", encoding="utf-8")
        status, body = self.get()
        self.assertEqual(status, 503)
        self.assertIn("import", json.loads(body)["detail"])
        self.path.unlink()
        self.assertEqual(self.get()[0], 503)

    def test_non_tsar_legacy_api_is_verbatim_with_original_error_statuses(self):
        service = phases.FileLedger(self.store, "T_arc", pathlib.Path(self._tmp.name), "jade_lab", self.path)
        self.srv.room.phase_ledger = service
        raw = b'{"phases": [{"n": 2, "observations": ["a", "b"]}]}'
        self.path.write_bytes(raw)
        self.assertEqual(self.get(), (200, raw))
        self.path.write_bytes(b"{broken")
        self.assertEqual(self.get()[0], 500)
        self.path.unlink()
        self.assertEqual(self.get()[0], 503)


if __name__ == "__main__":
    unittest.main()
