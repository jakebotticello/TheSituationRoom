"""oc#41: The owner's OC Conversation, paged from the log's conv_index (room/conversation.py page/last_from) and served at
GET /api/conversation. The pins are oc room:17916/17943 and cxc2 room:17962, moved to the durable index in L2a (oc 191008,
REV 190986): the shared fixture's ids in rowid order, a page boundary that holds across later appends, the boot snapshot
equal to the index's newest N, and every wrong parameter a 400 by name.

    python -m unittest room.tests.test_conversation_api
"""
import json
import pathlib
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request

from room import config, conversation, db, roomconfig
from room.server import make_server
from room.store import Store

ARC = "A"


def msg(frm="jake", to=("oc7",), arc=ARC, **kw):
    return dict({"frm": frm, "to": list(to), "arc": arc, "kind": "say"}, **kw)


def ids(events):
    return [e["id"] for e in events]


class WithLog(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)

    def add(self, *events):
        """Append each event (its body is `m<rowid>`): the ids are room:1, room:2, ... in call order."""
        for e in events:
            self.log.append(**dict(e, body=e.get("body", f"m{self.log.head() + 1}")))


class Page(WithLog):
    def test_pages_walk_back_oldest_first_to_the_start(self):
        self.add(*(msg(frm="oc7", to=("jake",)) if i % 2 else msg() for i in range(1, 8)))
        got, older, more = conversation.page(self.log, ARC, "oc7", 3)
        self.assertEqual((ids(got), older, more), (["room:5", "room:6", "room:7"], "room:5", True))
        got, older, more = conversation.page(self.log, ARC, "oc7", 3, before=older)
        self.assertEqual((ids(got), older, more), (["room:2", "room:3", "room:4"], "room:2", True))
        got, older, more = conversation.page(self.log, ARC, "oc7", 3, before=older)
        self.assertEqual((ids(got), older, more), (["room:1"], None, False))

    def test_a_boundary_holds_across_later_appends(self):
        self.add(*(msg() for _ in range(5)))
        first, older, _ = conversation.page(self.log, ARC, "oc7", 2)
        self.add(msg(frm="cc1", to=("cc2",)), msg(), msg(frm="cc1", to=("cc2",)))        # unrelated, then selected
        second, older, _ = conversation.page(self.log, ARC, "oc7", 2, before=older)
        third, _, more = conversation.page(self.log, ARC, "oc7", 2, before=older)
        self.assertEqual(ids(third + second + first), [f"room:{i}" for i in range(1, 6)])      # no gap, dup or reorder
        self.assertFalse(more)

    def test_other_arcs_other_pairs_and_huddles_are_not_in_it(self):
        self.add(msg(), msg(arc="B"), msg(frm="cc1"), msg(to=("cc1",)), msg(), msg(meta={"huddle": True}))
        self.assertEqual(ids(conversation.page(self.log, ARC, "oc7", 200)[0]), ["room:1", "room:5"])
        self.assertEqual(ids(conversation.page(self.log, "B", "oc7", 200)[0]), ["room:2"])

    def test_the_snapshot_is_the_newest_n_of_the_same_index(self):
        self.add(*(msg() for _ in range(29)))
        self.assertEqual(conversation.last_from(self.log, "oc7", ARC, 5), conversation.page(self.log, ARC, "oc7", 5)[0])
        self.assertEqual(len(conversation.last_from(self.log, "oc7", ARC)), config.OC_CONVERSATION_MESSAGES)

    def test_a_before_it_does_not_hold_is_named(self):
        self.add(msg(), msg(frm="cc1", to=("cc2",)), msg(arc="B"))
        for before in ("room:2", "room:3", "room:999", "room:x", "relay:A/f.md", "oc7"):
            with self.subTest(before):
                with self.assertRaisesRegex(conversation.NotInConversation, before):
                    conversation.page(self.log, ARC, "oc7", 5, before=before)

    def test_a_page_is_the_events_in_the_stream_shape_without_a_seq(self):
        self.add(msg())
        (got,), _, _ = conversation.page(self.log, ARC, "oc7", 5)
        self.assertEqual((got["id"], got["from"], got["to"], got["body"], got["source"]),
                         ("room:1", "jake", ["oc7"], "m1", {"type": "room", "rowid": 1}))
        self.assertNotIn("seq", got)


class Cfg:
    def __init__(self, oc_holders):
        self.oc = {arc: tuple(holders) for arc, holders in oc_holders.items()}

    def holders(self, role, arc=config.ROOM_ARC):
        return self.oc.get(arc, ()) if role == "OC" else ()


class Route(WithLog):
    def setUp(self):
        super().setUp()
        self.store = Store()
        self.add(*(msg() for _ in range(5)))
        self.cfg({ARC: ["oc7"]})
        self.srv = make_server(self.store, "t", port=0, room=types.SimpleNamespace(log=self.log))
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def cfg(self, holders):
        was = roomconfig.freeze(Cfg(holders))
        self.addCleanup(roomconfig.freeze, was)

    def get(self, query):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{self.url}/api/conversation?{query}", headers={"X-Room-Token": "t"}), timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_a_page_names_the_seat_and_the_chair(self):
        status, out = self.get(f"arc={ARC}&seat=OC&limit=2")
        self.assertEqual(status, 200)
        self.assertEqual(out["identity"], {"arc": ARC, "seat": "OC", "chair": "oc7"})
        self.assertEqual((ids(out["events"]), out["older_before"], out["more"]), (["room:4", "room:5"], "room:4", True))
        status, out = self.get(f"arc={ARC}&seat=OC&limit=200&before=room:4")
        self.assertEqual((status, ids(out["events"]), out["more"]), (200, ["room:1", "room:2", "room:3"], False))

    def test_every_wrong_parameter_is_a_400_by_name(self):
        for query, named in ((f"arc={ARC}&seat=OC&chair=oc7", "chair"), (f"seat=OC", "arc"),
                             (f"arc={ARC}&seat=ENG", "seat"), (f"arc={ARC}", "seat"),
                             (f"arc={ARC}&seat=OC&limit=0", "limit"), (f"arc={ARC}&seat=OC&limit=201", "limit"),
                             (f"arc={ARC}&seat=OC&limit=x", "limit"), (f"arc={ARC}&seat=OC&before=room:99", "room:99")):
            with self.subTest(query):
                status, out = self.get(query)
                self.assertEqual(status, 400)
                self.assertIn(named, out["detail"])

    def test_a_blank_before_is_a_400_not_the_newest_page(self):
        """oc#86: `before=` used to read as no cursor, so a reader that lost its cursor was handed the newest page again."""
        for query in (f"arc={ARC}&seat=OC&before=", f"arc={ARC}&seat=OC&limit=2&before="):
            with self.subTest(query):
                status, out = self.get(query)
                self.assertEqual(status, 400)
                self.assertIn("before", out["detail"])

    def test_no_oc_is_an_empty_200_and_two_ocs_are_a_named_conflict(self):
        self.cfg({})
        status, out = self.get(f"arc={ARC}&seat=OC")
        self.assertEqual((status, out), (200, {"identity": {"arc": ARC, "seat": "OC", "chair": None},
                                               "events": [], "older_before": None, "more": False}))
        self.cfg({ARC: ["oc7", "oc8"]})
        status, out = self.get(f"arc={ARC}&seat=OC")
        self.assertEqual(status, 409)
        self.assertIn("oc7", out["detail"])
        self.assertIn("oc8", out["detail"])

    def test_each_arc_uses_its_own_oc_history(self):
        self.cfg({ARC: ["oc7"], "B": ["oc8"]})
        self.add(msg(arc="B", frm="oc8", to=("jake",)), msg(arc="B", frm="oc7", to=("jake",)))
        status, out = self.get("arc=B&seat=OC")
        self.assertEqual((status, out["identity"], ids(out["events"])),
                         (200, {"arc": "B", "seat": "OC", "chair": "oc8"}, ["room:6"]))

    def test_a_daemon_without_a_log_says_so(self):
        srv = make_server(self.store, "t", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/conversation?arc={ARC}&seat=OC", headers={"X-Room-Token": "t"}), timeout=10)
            self.fail("expected a 503")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 503)


if __name__ == "__main__":
    unittest.main()
