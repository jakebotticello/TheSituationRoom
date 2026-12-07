"""GET /api/state.desk_shadow carries the arc's jake_asks and answer_refs counts (oc 200570), read on the room's own log."""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.request

from room import db, mcp
from room.server import make_server
from room.store import Store

ARC = "T_arc"


class DeskCountsRoute(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store()
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.srv = make_server(self.store, "tok", port=0, room=mcp.Room(self.store, self.log, ARC))
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def state(self):
        with urllib.request.urlopen(urllib.request.Request(self.url + "/api/state", headers={"X-Room-Token": "tok"}), timeout=10) as r:
            return json.loads(r.read())

    def test_the_counts_ride_with_the_tally(self):
        self.log.append(frm="eng_cc1", to=["jake"], kind="ask", arc=ARC, body="- D1: a")
        self.log.append(frm="jake", to=["eng_cc1"], kind="answer", arc=ARC, refs=["room:1"], meta={"tag": "D1"})
        shadow = self.state()["desk_shadow"]
        self.assertEqual((shadow["jake_asks"], shadow["answer_refs"], shadow["compared"]), (1, 1, 0))

    def test_a_failing_count_names_itself_and_never_fails_the_route(self):
        self.log.desk_counts = lambda arc: 1 / 0
        state = self.state()
        self.assertNotIn("jake_asks", state["desk_shadow"])
        self.assertIn("ZeroDivisionError", state["errors"]["desk_shadow"]["detail"])
