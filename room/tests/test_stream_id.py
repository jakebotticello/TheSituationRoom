"""Phase 14: GET /api/stream?id=room:<digits>, the exact-id read behind the phase modal's evidence chips (oc room:123097 on
cxs2 room:123084): one event by id, even one no Stream page from a later cursor reaches, a named 404 for a missing id,
and id mixed with any other parameter refused by name.

    python -m unittest room.tests.test_stream_id
"""
import json
import threading
import unittest
import urllib.error
import urllib.request

from room.server import make_server
from room.store import Store


class StreamById(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        for n in range(1, 31):
            self.store.upsert_event({"id": f"room:{n}", "arc": "A", "from": "oc", "to": ["jake"], "kind": "say",
                                     "body": f"event {n}"})
        srv = make_server(self.store, "t", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{srv.server_address[1]}"

    def get(self, query):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{self.url}/api/stream?{query}", headers={"X-Room-Token": "t"}), timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_an_exact_id_returns_that_one_event_even_outside_the_loaded_page(self):
        status, page = self.get("since=20&limit=5")
        self.assertEqual(status, 200)
        self.assertNotIn("room:3", [e["id"] for e in page["events"]])
        status, out = self.get("id=room:3")
        self.assertEqual((status, out["event"]["id"], out["event"]["body"]), (200, "room:3", "event 3"))
        self.assertEqual(out["boot_id"], self.store.boot_id)

    def test_a_missing_id_is_a_named_404(self):
        status, out = self.get("id=room:999")
        self.assertEqual((status, out["error"]), (404, "not found"))
        self.assertIn("room:999", out["detail"])

    def test_id_is_refused_mixed_or_malformed(self):
        for query, named in (("id=room:3&since=0", "since"), ("id=room:3&q=event", "q"), ("id=room:3&arc=A", "arc"),
                             ("id=relay:A/x.md", "room:<digits>"), ("id=room:3x", "room:<digits>"), ("id=", "room:<digits>")):
            with self.subTest(query):
                status, out = self.get(query)
                self.assertEqual(status, 400)
                self.assertIn(named, out["detail"])


if __name__ == "__main__":
    unittest.main()
