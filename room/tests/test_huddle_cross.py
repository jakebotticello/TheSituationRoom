"""orch#140 S3: the cross-room huddle's marker, its per-room OC resolution, its send as the owner, the marker echo on a reply, and the
grouping of a reply by its full attested sender.

    python -m unittest room.tests.test_huddle_cross
"""
import http.client
import json
import pathlib
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import bridge, config, db, huddle, huddle_cross, jsonstore, letters_in, letters_out, mcp, registry, roomconfig, service, steward_link, switchboard_creds as creds
from room.seating import Seating
from room.server import make_server
from room.store import Store

TOKEN = "t" * 40
ARC = "T_arc"
TAGS = {"osprey": "osprey", "tsar": "tsar_arc", "other": "other"}
OCS = {"osprey": "oc", "tsar": "oc2", "other": "oc3"}


RID = "a" * 32


def answer(brief, rid=RID, echo=RID):
    """What steward_link.call returns for the real GET /api/steward/brief: server._steward_export answers
    {"receipt": {"id", "logged"}, "data": <brief>}, and call hands back the receipt id it sent as the third item."""
    return 200, {"receipt": {"id": echo, "logged": True}, "data": brief}, rid


def brief_for(room_id):
    return answer({"oc": {"chair": OCS[room_id]}})


class Rig(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        token = self.tmp.joinpath(*creds.ROOM_COPY)
        token.parent.mkdir(parents=True)
        token.write_text(TOKEN, encoding="ascii")
        cfg = roomconfig.RoomConfig(chairs={name: roomconfig.Chair("codex", roles=(role,), arc=ARC)
                                           for name, role in (("c1", "ENG"), ("soc", "OC"))})
        old = roomconfig.freeze(cfg)
        self.addCleanup(roomconfig.freeze, old)
        self.path = self.tmp / "huddle_rooms.json"
        for patch in (mock.patch.object(config, "LETTERS_OUT", True), mock.patch.object(config, "ROOM_HOME", self.tmp),
                      mock.patch.object(huddle_cross, "PATH", self.path),
                      mock.patch.object(config, "STATE", self.tmp / "state"), mock.patch.object(config, "ROOM_TAG", "steward"),
                      mock.patch.object(huddle, "PATH", self.tmp / "huddle.json"), mock.patch.object(mcp.hidden_seats, "load", return_value=set()),
                      mock.patch.object(registry, "get", side_effect=lambda room_id: {"arc": room_id} if room_id in TAGS else self.missing(room_id))):
            patch.start()
            self.addCleanup(patch.stop)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)

    @staticmethod
    def missing(room_id):
        raise KeyError(room_id)

    def send(self, rooms, body="hi team", cap=4000, resolver=None, **kw):
        posted = []
        with mock.patch.object(letters_out, "_post", side_effect=lambda t, letter: (posted.append(letter) or
                                                                                     (200, json.dumps({"delivery_id": letter["delivery_id"], "state": "queued"}).encode()))):
            out = huddle_cross.send(self.log, self.store, ARC, body, rooms, cap, resolver=resolver or self.resolver, path=self.path, **kw)
        return out, posted

    def resolver(self, room_id):
        return {"osprey": ("oc@osprey", None), "tsar": ("oc2@tsar_arc", None)}.get(room_id, (None, "no OC holder"))


class Marker(unittest.TestCase):
    def test_a_marker_round_trips_and_only_the_first_line_counts(self):
        line = huddle.marker("h-0123456789ab", ["jake", "soc", "oc@osprey"], "soc@steward")
        self.assertEqual(huddle.parse_marker(line + "body"), ("h-0123456789ab", line))
        self.assertIsNone(huddle.parse_marker("hello\n" + line))
        self.assertIsNone(huddle.parse_marker(line.rstrip("\n")))                    # a marker line ends with its newline
        self.assertIsNone(huddle.parse_marker(None))

    def test_bad_ids_and_oversized_participants_are_refused_by_name(self):
        for bad in ("h-XYZ", "h-0123456789a", "x-0123456789ab", "h-0123456789abc"):
            self.assertIsNone(huddle.parse_marker(f"[huddle {bad} | jake | reply to a@b]\nx"), bad)
        with self.assertRaises(huddle.HuddleError):
            huddle.marker("h-0123456789ab", ["n" * 40] * 10, "soc@steward")

    def test_new_ids_parse_and_differ(self):
        first, second = huddle.new_id(), huddle.new_id()
        self.assertNotEqual(first, second)
        self.assertEqual(huddle.parse_marker(huddle.marker(first, ["jake"], "a@b") + "x")[0], first)


class Resolve(unittest.TestCase):
    def go(self, call):
        with mock.patch.object(registry, "get", return_value={"arc": "Osprey"}):
            return huddle_cross.resolve("website", call=call)

    def test_one_oc_holder_is_chair_at_tag(self):
        self.assertEqual(self.go(lambda room, endpoint: answer({"oc": {"chair": "oc4"}})), ("oc4@osprey", None))

    def test_the_brief_is_read_from_the_real_envelope_not_the_bare_brief(self):
        """The first build read answer["oc"], which no real room sends; every linked room then refused as having no OC section."""
        bare = (200, {"oc": {"chair": "oc4"}}, RID)
        address, reason = self.go(lambda room, endpoint: bare)
        self.assertIsNone(address)
        self.assertIn("did not echo the receipt id", reason)

    def test_each_failure_is_a_reason_not_a_guess(self):
        def raises(room, endpoint):
            raise steward_link.StewardLinkError("unreachable", "x")
        for name, call, why in (("link", raises, "unreachable"), ("status", lambda r, e: (503, {}, RID), "HTTP 503"),
                                ("not json", lambda r, e: (200, None, RID), "HTTP 200"),
                                ("wrong receipt", lambda r, e: answer({"oc": {"chair": "oc4"}}, echo="b" * 32), "did not echo"),
                                ("receipt not an object", lambda r, e: (200, {"receipt": RID, "data": {"oc": {"chair": "oc4"}}}, RID), "did not echo"),
                                ("data not an object", lambda r, e: answer("x"), "no OC section"),
                                ("no section", lambda r, e: answer({}), "no OC section"),
                                ("none", lambda r, e: answer({"oc": {"unknown": "no OC holder"}}), "no OC holder"),
                                ("two", lambda r, e: answer({"oc": {"unknown": "more than one OC holder"}}), "more than one"),
                                ("no chair", lambda r, e: answer({"oc": {}}), "no OC chair"),
                                ("bad chair", lambda r, e: answer({"oc": {"chair": "a b"}}), "no OC chair")):
            with self.subTest(name):
                address, reason = self.go(call)
                self.assertIsNone(address)
                self.assertIn(why, reason)

    def test_an_unregistered_room_is_named(self):
        with mock.patch.object(registry, "get", side_effect=KeyError("x")):
            self.assertEqual(huddle_cross.resolve("ghost", call=lambda r, e: self.fail("called")), (None, "not a registered room"))


class RealBrief(unittest.TestCase):
    """resolve() against the real GET /api/steward/brief of a real server (not a hand-built fake): the envelope the fakes copy is the one
    the room sends."""
    ARC_ONE = "ARC_ONE"
    TOML = f'[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "{ARC_ONE}"\n[chairs.eng]\nvendor = "codex"\nroles = ["ENG"]\narc = "{ARC_ONE}"\n'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.bearer = "s" * 40
        token = self.tmp / "state" / "steward_link_in.token"
        token.parent.mkdir(parents=True)
        token.write_text(self.bearer, encoding="ascii")
        rows = {"alpha": {"id": "alpha", "arc": self.ARC_ONE}, "steward": {"id": "steward", "arc": "STEWARD"}}
        for patch in (mock.patch.object(config, "ROOM_HOME", self.tmp), mock.patch.object(config, "PROJECT", "alpha"),
                      mock.patch.object(config, "ROOM_ARC", self.ARC_ONE), mock.patch.object(registry, "load", lambda *a, **k: rows),
                      mock.patch.object(registry, "get", side_effect=lambda room_id: rows[room_id])):
            patch.start()
            self.addCleanup(patch.stop)
        was = roomconfig.freeze(roomconfig.parse(self.TOML))
        self.addCleanup(roomconfig.freeze, was)
        store, log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(log.close)
        store.roster = [{"chair": "oc", "arc": self.ARC_ONE, "state": "idle", "generation": 3, "unread": 0, "declared": True}]
        room = types.SimpleNamespace(log=log, store=store, arc=self.ARC_ONE, mode=None, phase_ledger=None, seats=types.SimpleNamespace(occupancy=object()))
        self.srv = make_server(store, "tok", port=0, room=room, seating=Seating(self.tmp / "seating.json", chairs=("oc", "eng")))
        self.srv.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def get_brief(self, room_id, endpoint):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        conn.request("GET", "/api/steward/brief", headers={"Authorization": f"Bearer {self.bearer}", "X-Steward-Receipt": RID})
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read()), RID

    def test_the_real_brief_names_the_oc_through_the_receipt_envelope(self):
        status, answer_, _ = self.get_brief("alpha", "brief")
        self.assertEqual((status, sorted(answer_)), (200, ["data", "receipt"]))               # the shape the fakes copy
        self.assertEqual(huddle_cross.resolve("alpha", call=self.get_brief), ("oc@arc_one", None))

    def test_the_bare_brief_the_first_build_read_is_not_what_a_room_sends(self):
        self.assertNotIn("oc", self.get_brief("alpha", "brief")[1])


class Send(Rig):
    def test_a_foreign_only_selection_posts_to_the_steward_oc_and_sends_a_letter_per_room_as_the_owner(self):
        out, posted = self.send(["osprey", "tsar"])
        self.assertEqual(out["local"], ["soc"])
        local = [e for e in self.store.events.values() if (e.get("meta") or {}).get("huddle_cross") == out["id"]]
        self.assertEqual([(e["from"], e["to"]) for e in local], [("jake", ["soc"])])
        self.assertEqual([(p["from"], p["to"], p["dest_tag"]) for p in posted], [("jake", "oc", "osprey"), ("jake", "oc2", "tsar_arc")])
        self.assertTrue(all(p["body"].startswith(f"[huddle {out['id']} | jake, soc, oc@osprey, oc2@tsar_arc | reply to soc@steward]\nhi team")
                            for p in posted))
        self.assertEqual([r["state"] for r in out["rooms"]], ["queued", "queued"])

    def test_a_room_that_cannot_name_one_oc_is_refused_by_name_and_the_others_still_go(self):
        out, posted = self.send(["osprey", "other"])
        self.assertEqual([(r["room"], r["state"]) for r in out["rooms"]], [("osprey", "queued"), ("other", "refused")])
        self.assertEqual(out["rooms"][1]["reason"], "no OC holder")
        self.assertEqual(len(posted), 1)
        record = jsonstore.load(self.path)["sends"][out["id"]]
        self.assertEqual([(r["room"], r["state"]) for r in record["rooms"]], [("osprey", "queued"), ("other", "refused")])
        self.assertNotIn("delivered", json.dumps(record))
        self.assertNotIn("other", [p["dest_tag"] for p in posted])

    def test_ticked_local_seats_join_the_local_post_once(self):
        huddle.set_members(ARC, ["c1", "soc"])
        out, _ = self.send(["osprey"])
        self.assertEqual(out["local"], ["c1", "soc"])

    def test_refusals_record_and_send_nothing(self):
        cases = (("no room", dict(rooms=[]), "no room is ticked"), ("empty body", dict(rooms=["osprey"], body="  "), "empty"),
                 ("nobody resolves", dict(rooms=["other"]), "no ticked room can be reached"),
                 ("over the cap", dict(rooms=["osprey"], cap=40), "limit a room accepts"))
        for name, args, why in cases:
            with self.subTest(name), mock.patch.object(letters_out, "_post") as post:
                with self.assertRaises(huddle.HuddleError) as caught:
                    self.send(**args)
            self.assertIn(why, str(caught.exception))
            post.assert_not_called()
        with mock.patch.object(config, "LETTERS_OUT", False), self.assertRaises(huddle.HuddleError):
            self.send(["osprey"])
        self.assertEqual((self.log.since(0), jsonstore.load(self.path)), ([], {}))

    def test_the_cap_counts_bytes_not_characters(self):
        """P37-7: a receiving room checks the encoded text, so non-ASCII text over the byte cap is refused here, not 413'd there."""
        with mock.patch.object(huddle, "marker", return_value="[m]\n"), mock.patch.object(letters_out, "_post") as post:
            with self.assertRaises(huddle.HuddleError) as caught:
                self.send(["osprey"], body="é" * 10, cap=20)       # 14 characters, 24 bytes
            self.assertIn("24 bytes", str(caught.exception))
            post.assert_not_called()
            self.send(["osprey"], body="é" * 8, cap=20)             # 12 characters, 20 bytes: at the cap, allowed

    def test_the_steward_oc_must_be_exactly_one(self):
        for chairs, why in (({"c1": roomconfig.Chair("codex", roles=("ENG",), arc=ARC)}, "no OC holder"),
                            ({name: roomconfig.Chair("codex", roles=("OC",), arc=ARC) for name in ("a1", "a2")}, "more than one OC holder")):
            old = roomconfig.freeze(roomconfig.RoomConfig(chairs=chairs))
            self.addCleanup(roomconfig.freeze, old)
            with self.subTest(why), self.assertRaises(huddle.HuddleError) as caught:
                self.send(["osprey"])
            self.assertIn(why, str(caught.exception))

    def test_the_send_record_exists_before_the_post(self):
        seen = []
        real = db.record

        def watch(*args, **fields):
            seen.append(jsonstore.load(self.path).get("sends"))
            return real(*args, **fields)
        with mock.patch.object(db, "record", watch):
            out, _ = self.send(["osprey"])
        self.assertTrue(seen[0] and out["id"] in seen[0])
        self.assertEqual(seen[0][out["id"]]["rooms"][0]["state"], "pending")

    def test_a_definite_letter_refusal_is_a_refused_row_with_the_reason(self):
        with mock.patch.object(letters_out, "send", side_effect=letters_out.Refusal("this room has no switchboard credential")):
            out = huddle_cross.send(self.log, self.store, ARC, "hi", ["osprey"], 4000, resolver=self.resolver, path=self.path)
        self.assertEqual((out["rooms"][0]["state"], "credential" in out["rooms"][0]["reason"]), ("refused", True))

    def test_a_not_queued_letter_keeps_its_reason_on_the_row_and_the_record(self):
        """Fable 661462 F1: letters_out says why a letter was not queued (letter.error); the row and the persisted record keep it."""
        down = {"letter": {"delivery_id": "d-1", "state": "not queued", "error": "the switchboard is not running"}}
        up = {"letter": {"delivery_id": "d-2", "state": "queued"}}
        with mock.patch.object(letters_out, "send", side_effect=[down, up]):
            out = huddle_cross.send(self.log, self.store, ARC, "hi", ["osprey", "tsar"], 4000, resolver=self.resolver, path=self.path)
        self.assertEqual([(r["state"], r.get("reason")) for r in out["rooms"]],
                         [("not queued", "the switchboard is not running"), ("queued", None)])
        saved = jsonstore.load(self.path)["sends"][out["id"]]["rooms"]
        self.assertEqual([(r["state"], r.get("reason")) for r in saved], [("not queued", "the switchboard is not running"), ("queued", None)])

    def test_an_address_in_this_room_s_own_tag_is_refused_not_sent(self):
        out, posted = self.send(["osprey"], resolver=lambda room: ("oc@steward", None))
        self.assertEqual((out["rooms"][0]["state"], posted), ("refused", []))

    def test_a_letter_as_the_owner_needs_the_flag_and_the_name(self):
        tgt = letters_out.Target("oc@osprey", "oc", "osprey")
        with self.assertRaises(letters_out.Refusal):
            letters_out.send(self.log, self.store, "jake", ARC, tgt, "x", [])                       # the say path never sends as the owner
        with self.assertRaises(letters_out.Refusal):
            letters_out.send(self.log, self.store, "room", ARC, tgt, "x", [], as_jake=True)        # nor as any other reserved name
        self.assertEqual(self.log.since(0), [])


class Reply(Rig):
    LINE = "[huddle h-0123456789ab | jake, soc, oc@osprey | reply to soc@steward]\n"

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(config, "ROOM_TAG", "osprey")            # these tests are the replying room, not the Steward
        patch.start()
        self.addCleanup(patch.stop)
        self.inbound = db.record(self.log, self.store, frm="soc@steward", to=["c1"], kind="say", arc=ARC, body=self.LINE + "hi",
                                 meta={"via": "switchboard"})
        self.tgt = letters_out.Target("soc@steward", "soc", "steward")

    def reply(self, body="my answer", refs=None, cap=4000):
        posted = []
        refs = [self.inbound["id"]] if refs is None else refs
        with mock.patch.object(letters_out, "_post", side_effect=lambda t, letter: (posted.append(letter) or
                                                                                     (200, json.dumps({"delivery_id": letter["delivery_id"], "state": "queued"}).encode()))):
            letters_out.send(self.log, self.store, "c1", ARC, self.tgt, body, refs, cap=cap)
        return posted[0]["body"]

    def test_a_reply_citing_a_marked_letter_gets_the_marker_line(self):
        self.assertEqual(self.reply(), self.LINE + "my answer")

    def test_an_unreferenced_reply_is_ordinary_mail(self):
        self.assertEqual(self.reply(refs=[]), "my answer")

    def test_a_reply_that_already_has_the_marker_is_not_doubled(self):
        self.assertEqual(self.reply(body=self.LINE + "mine"), self.LINE + "mine")

    def test_a_marker_that_would_not_fit_the_cap_is_not_added(self):
        self.assertEqual(self.reply(cap=len("my answer") + len(self.LINE) - 1), "my answer")
        self.assertEqual(self.reply(cap=len("my answer") + len(self.LINE)), self.LINE + "my answer")

    def test_no_cap_means_no_echo(self):
        self.assertEqual(self.reply(cap=None), "my answer")

    def test_a_ref_that_is_local_unmarked_or_unknown_adds_nothing(self):
        local = db.record(self.log, self.store, frm="c1", to=["c1"], kind="say", arc=ARC, body=self.LINE + "x")        # no via: not a letter
        plain = db.record(self.log, self.store, frm="soc@steward", to=["c1"], kind="say", arc=ARC, body="plain", meta={"via": "switchboard"})
        for refs in ([local["id"]], [plain["id"]], ["room:999999999"]):
            self.assertEqual(self.reply(refs=refs), "my answer", refs)

    def test_the_say_tool_passes_the_cap_so_a_reply_through_it_is_echoed(self):
        room = mcp.Room(self.store, self.log, ARC)
        room.chairs = mcp.Chairs(self.tmp / "chair_tokens.json")
        room.chairs.mint("c1")
        posted = []
        with mock.patch.object(letters_out, "_post", side_effect=lambda t, letter: (posted.append(letter) or
                                                                                     (200, json.dumps({"delivery_id": letter["delivery_id"], "state": "queued"}).encode()))):
            reply = mcp.handle(room, "c1", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "say", "arguments": {"to": "soc@steward", "body": "via tool", "refs": [self.inbound["id"]]}}})["result"]
        self.assertFalse(reply["isError"], reply)
        self.assertEqual(posted[0]["body"], self.LINE + "via tool")


class Group(Rig):
    LINE = Reply.LINE

    def setUp(self):
        super().setUp()
        jsonstore.write_atomic(self.path, {"sends": {"h-0123456789ab": {"id": "h-0123456789ab", "rooms": [
            {"room": "osprey", "address": "oc@osprey", "state": "queued"}, {"room": "other", "address": None, "state": "refused"}]}}})

    def event(self, frm="oc@osprey", body=None, via="switchboard"):
        return {"from": frm, "body": self.LINE + "ok" if body is None else body, "meta": {"via": via}}

    def test_the_recorded_oc_address_joins_the_huddle(self):
        self.assertEqual(huddle_cross.group_of(self.event(), self.path), "h-0123456789ab")

    def test_another_chair_of_a_participating_room_does_not(self):
        self.assertIsNone(huddle_cross.group_of(self.event(frm="eng@osprey"), self.path))

    def test_the_oc_name_in_another_room_does_not(self):
        self.assertIsNone(huddle_cross.group_of(self.event(frm="oc@other"), self.path))

    def test_an_unknown_id_a_missing_marker_or_a_local_event_stays_ordinary_mail(self):
        for name, ev in (("unknown id", self.event(body=self.LINE.replace("0123456789ab", "ffffffffffff") + "x")),
                         ("no marker", self.event(body="hello")), ("not a letter", self.event(via="")),
                         ("not an event", None)):
            with self.subTest(name):
                self.assertIsNone(huddle_cross.group_of(ev, self.path))


class Route(Rig):
    """POST /api/huddle/cross: the Steward window's Huddle composer reaches huddle_cross.send through it."""

    def setUp(self):
        super().setUp()
        for patch in (mock.patch.object(config, "PROJECT", service.ID), mock.patch.object(huddle_cross, "PATH", self.path),
                      mock.patch.object(steward_link, "call", side_effect=self.brief)):
            patch.start()
            self.addCleanup(patch.stop)
        self.room = mcp.Room(self.store, self.log, ARC)
        seating = Seating(self.tmp / "seating.json", chairs=("c1", "soc"), arc=ARC)
        self.srv = make_server(self.store, "tok", port=0, room=self.room, seating=seating)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.posted = []

    @staticmethod
    def brief(room_id, endpoint):
        if room_id == "other":
            raise steward_link.StewardLinkError("unreachable", "x")
        return brief_for(room_id)

    def http(self, body, origin=True):
        headers = {"Content-Type": "application/json", "X-Room-Token": "tok", **({"Origin": self.url} if origin else {})}
        request = urllib.request.Request(self.url + "/api/huddle/cross", method="POST", headers=headers, data=json.dumps(body).encode())
        with mock.patch.object(letters_out, "_post", side_effect=lambda t, letter: (self.posted.append(letter) or
                                                                                     (200, json.dumps({"delivery_id": letter["delivery_id"], "state": "queued"}).encode()))):
            try:
                with urllib.request.urlopen(request, timeout=10) as reply:
                    return reply.status, json.loads(reply.read())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read())

    def get(self, query=f"?arc={ARC}"):
        request = urllib.request.Request(self.url + "/api/huddle/cross" + query, headers={"X-Room-Token": "tok", "Origin": self.url})
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_the_get_lists_the_sends_with_the_replies_the_server_grouped(self):
        code, sent = self.http({"body": "hello", "rooms": ["osprey"]})
        self.assertEqual(code, 200, sent)
        db.record(self.log, self.store, frm="oc@osprey", to=["soc"], kind="say", arc=ARC, meta={"via": "switchboard"},
                  body=huddle.marker(sent["id"], ["jake"], "soc@steward") + "got it")
        db.record(self.log, self.store, frm="eng@osprey", to=["soc"], kind="say", arc=ARC, meta={"via": "switchboard"},
                  body=huddle.marker(sent["id"], ["jake"], "soc@steward") + "not mine")
        code, out = self.get()
        self.assertEqual((code, out["arc"], [s["id"] for s in out["sends"]]), (200, ARC, [sent["id"]]))
        self.assertEqual([(e["from"], e["body"].split("\n", 1)[1]) for e in out["sends"][0]["replies"]], [("oc@osprey", "got it")])
        self.assertEqual(out["sends"][0]["rooms"][0]["state"], "queued")

    def test_the_get_refuses_a_non_steward_room_an_unknown_parameter_and_another_arc_by_name(self):
        with mock.patch.object(config, "PROJECT", "osprey_room"):
            self.assertEqual(self.get()[0], 403)
        for query, why in (("?arc=" + ARC + "&x=1", "takes arc"), ("", "this room's arc"), ("?arc=other", "this room's arc")):
            with self.subTest(query):
                code, out = self.get(query)
                self.assertEqual(code, 400, out)
                self.assertIn(why, json.dumps(out))

    def test_the_echo_is_the_per_room_rows_and_the_letters_went_out_as_the_owner(self):
        code, out = self.http({"body": "hello", "rooms": ["osprey", "other"]})
        self.assertEqual(code, 200, out)
        self.assertEqual((out["local"], [(r["room"], r["address"], r["state"]) for r in out["rooms"]]),
                         (["soc"], [("osprey", "oc@osprey", "queued"), ("other", None, "refused")]))
        self.assertIn("unreachable", out["rooms"][1]["reason"])
        self.assertEqual([(p["from"], p["to"], p["dest_tag"]) for p in self.posted], [("jake", "oc", "osprey")])

    def test_keys_and_rooms_are_refused_by_name_and_nothing_is_recorded(self):
        for body, why in (({"body": "x"}, "exactly {body, rooms}"), ({"body": "x", "rooms": [], "arc": "a"}, "exactly {body, rooms}"),
                          ({"body": "x", "rooms": "osprey"}, "list of room ids"), ({"body": "x", "rooms": ["../x"]}, "list of room ids"),
                          ({"body": "x", "rooms": [3]}, "list of room ids"), ({"body": "x", "rooms": []}, "no room is ticked"),
                          ({"body": " ", "rooms": ["osprey"]}, "empty"), ({"body": "x", "rooms": ["other"]}, "no ticked room can be reached")):
            with self.subTest(body):
                code, out = self.http(body)
                self.assertEqual(code, 400, out)
                self.assertIn(why, json.dumps(out))
        self.assertEqual((self.posted, self.log.since(0)), ([], []))

    def test_only_the_steward_room_and_only_with_the_browser_origin(self):
        good = {"body": "x", "rooms": ["osprey"]}
        with mock.patch.object(config, "PROJECT", "osprey_room"):
            self.assertEqual(self.http(good)[0], 403)
        self.assertEqual(self.http(good, origin=False)[0], 403)
        self.assertEqual((self.posted, self.log.since(0)), ([], []))


class Classify(Rig):
    """huddle_cross.classify: a letter is a turn of a recorded send by its marker, or, with none, by the exact OC address within OPEN_S."""

    def setUp(self):
        super().setUp()
        self.sent, _ = self.send(["osprey"])                       # recorded with reply chair "soc" and OC address oc@osprey

    def letter(self, frm="oc@osprey", to=("soc",), body="ack", via="switchboard"):
        return {"from": frm, "to": list(to), "body": body, "meta": {"via": via}}

    def test_an_unmarked_reply_from_the_recorded_oc_to_the_reply_chair_is_the_sends_turn(self):
        self.assertEqual(huddle_cross.classify(self.letter(), self.path), self.sent["id"])

    def test_a_marked_reply_keeps_the_exact_id_route_even_past_the_open_window(self):
        marked = self.letter(body=huddle.marker(self.sent["id"], ["jake"], "soc@steward") + "ack")
        later = lambda: time.time() + huddle_cross.OPEN_S + 60
        self.assertEqual(huddle_cross.classify(marked, self.path, now=later), self.sent["id"])
        self.assertIsNone(huddle_cross.classify(self.letter(), self.path, now=later))

    def test_a_marker_that_fails_the_exact_check_is_ordinary_mail_never_the_newest_sends_turn(self):
        newer, _ = self.send(["osprey"], clock=lambda: time.time() + 5)           # two open sends, so a fallback would have a target
        for name, hid in (("an unknown id", "h-ffffffffffff"), ("an id with no record of this OC", "h-000000000000")):
            table = jsonstore.load(self.path)
            table["sends"]["h-000000000000"] = {"id": "h-000000000000", "created": time.time(), "reply": "soc", "rooms": [{"room": "x", "address": "oc@elsewhere"}]}
            jsonstore.write_atomic(self.path, table)
            with self.subTest(name):
                self.assertIsNone(huddle_cross.classify(self.letter(body=huddle.marker(hid, ["jake"], "soc@steward") + "ack"), self.path))
        older = self.letter(body=huddle.marker(self.sent["id"], ["jake"], "soc@steward") + "ack")
        self.assertEqual(huddle_cross.classify(older, self.path), self.sent["id"])          # marked with the older send's id: that send, not the newer
        self.assertEqual(huddle_cross.classify(self.letter(), self.path), newer["id"])      # the same letter with no marker still falls back

    def test_each_other_letter_stays_ordinary_mail(self):
        for name, ev in (("another chair of that room", self.letter(frm="eng@osprey")), ("an OC of another room", self.letter(frm="oc@tsar_arc")),
                         ("not to the reply chair", self.letter(to=("c1",))), ("not a letter", self.letter(via="")), ("not an event", None)):
            with self.subTest(name):
                self.assertIsNone(huddle_cross.classify(ev, self.path))

    def test_the_newest_qualifying_send_wins_and_a_send_without_a_reply_chair_never_matches(self):
        newer, _ = self.send(["osprey"], clock=lambda: time.time() + 5)
        self.assertEqual(huddle_cross.classify(self.letter(), self.path), newer["id"])
        table = jsonstore.load(self.path)
        for record in table["sends"].values():
            record.pop("reply")                                      # a record from before this field
        jsonstore.write_atomic(self.path, table)
        self.assertIsNone(huddle_cross.classify(self.letter(), self.path))


class Threads(Rig):
    """huddle_cross.threads: the newest sends with the replies the server ties to each, read from the log."""

    def reply(self, hid, frm="oc@osprey", arc=ARC, via="switchboard", text="answer", on_store=True):
        fields = dict(frm=frm, to=["soc"], kind="say", arc=arc, body=huddle.marker(hid, ["jake"], "soc@steward") + text, meta={"via": via})
        return db.record(self.log, self.store, **fields) if on_store else self.log.append(**fields)

    def test_the_post_rowid_is_recorded_and_the_replies_are_grouped_by_marker_and_full_address(self):
        first, _ = self.send(["osprey"])
        kept = [self.reply(first["id"], text="one")]                  # arrives BEFORE the second send: the read's floor is the OLDEST post
        second, _ = self.send(["osprey", "tsar"])
        kept += [self.reply(second["id"], text="two"), self.reply(first["id"], text="three")]
        self.reply(first["id"], frm="eng@osprey", text="another chair")              # another chair of a participating room
        self.reply(first["id"], frm="oc2@tsar_arc", text="an OC of a room not in that send")
        self.reply("h-ffffffffffff", text="unknown id")
        self.reply(first["id"], via="", text="not a letter")
        self.reply(first["id"], arc="other_arc", text="other arc")
        self.assertIsInstance(jsonstore.load(self.path)["sends"][first["id"]]["post"], int)
        out = huddle_cross.threads(self.log, ARC, self.path)
        self.assertEqual([t["id"] for t in out], [second["id"], first["id"]])              # newest first
        self.assertEqual([[e["body"].split("\n", 1)[1] for e in t["replies"]] for t in out], [["two"], ["one", "three"]])
        self.assertEqual([e["id"] for e in out[1]["replies"]], [kept[0]["id"], kept[2]["id"]])

    def test_an_unmarked_reply_the_receiver_stamped_is_grouped_by_its_id_and_full_address(self):
        sent, _ = self.send(["osprey"])
        meta = {"via": "switchboard", "huddle": True, "huddle_cross": sent["id"]}
        kept = db.record(self.log, self.store, frm="oc@osprey", to=["soc"], kind="say", arc=ARC, body="no marker", meta=meta)
        db.record(self.log, self.store, frm="eng@osprey", to=["soc"], kind="say", arc=ARC, body="another chair", meta=meta)
        db.record(self.log, self.store, frm="oc@osprey", to=["soc"], kind="say", arc=ARC, body="not a letter", meta={"huddle_cross": sent["id"]})
        [thread] = huddle_cross.threads(self.log, ARC, self.path)
        self.assertEqual([e["id"] for e in thread["replies"]], [kept["id"]])

    def test_a_reply_the_live_store_no_longer_holds_is_still_found_in_the_log(self):
        sent, _ = self.send(["osprey"])
        self.reply(sent["id"], on_store=False, text="only in the log")
        [thread] = huddle_cross.threads(self.log, ARC, self.path)
        self.assertEqual([e["body"].split("\n", 1)[1] for e in thread["replies"]], ["only in the log"])

    def test_only_the_newest_twenty_sends_are_listed_and_a_send_with_no_post_has_no_replies(self):
        ids = [self.send(["osprey"], clock=lambda n=n: 1000.0 + n)[0]["id"] for n in range(huddle_cross.THREADS + 3)]
        out = huddle_cross.threads(self.log, ARC, self.path)
        self.assertEqual([t["id"] for t in out], ids[:-huddle_cross.THREADS - 1:-1])
        table = jsonstore.load(self.path)
        for record in table["sends"].values():
            record.pop("post")
        jsonstore.write_atomic(self.path, table)
        self.reply(ids[-1])
        self.assertEqual({t["id"]: t["replies"] for t in huddle_cross.threads(self.log, ARC, self.path)}, {i: [] for i in ids[-huddle_cross.THREADS:]})

    def test_no_sends_is_an_empty_list(self):
        self.assertEqual(huddle_cross.threads(self.log, ARC, self.path), [])


class Loopback(Rig):
    """The whole path through the real receiver code in one process (the Steward and the other room share one log here): NOT a real pair,
    which only an installed build can show. It pins what the receiver does with `jake` as a sender and where the reply lands."""

    def take(self, letter, source):
        full = {"delivery_id": letter["delivery_id"], "source_room": source, "from": letter["from"], "dest_room": "osprey_room",
                "to": letter["to"], "body": letter["body"], "created": "2026-10-24T00:00:00Z"}
        with mock.patch.object(registry, "load", return_value={"tsar": {"arc": "steward"}, "osprey": {"arc": "osprey"}}), \
                mock.patch.object(config, "PROJECT", "osprey_room"):
            self.assertEqual(letters_in.take(self.log, self.store, full, 4000)["stored"], True)
        return next(e for e in self.store.events.values() if (e.get("meta") or {}).get("delivery_id") == letter["delivery_id"])

    def test_the_owners_letter_is_mail_to_the_oc_that_wakes_it_and_its_reply_rejoins_by_full_address(self):
        out, posted = self.send(["osprey"], resolver=lambda room: ("c1@osprey", None))
        [letter] = posted
        inbound = self.take(letter, "tsar")
        self.assertEqual((inbound["from"], inbound["to"], inbound["body"]), ("jake@steward", ["c1"], letter["body"]))   # the reserved name is kept, not refused
        self.assertIn(inbound["id"], {e["id"] for e in bridge.unread(self.store, "c1", bridge.NO_CUTOFF)})               # the chair's inbox and wake read it
        replied = []
        with mock.patch.object(letters_out, "_post", side_effect=lambda t, lt: (replied.append(lt) or (200, json.dumps({"delivery_id": lt["delivery_id"], "state": "queued"}).encode()))):
            letters_out.send(self.log, self.store, "c1", ARC, letters_out.Target("soc@steward", "soc", "steward"), "answer", [inbound["id"]], cap=4000)
        [reply] = replied
        self.assertTrue(reply["body"].startswith(f"[huddle {out['id']} |"))
        back = self.take(reply, "osprey")
        self.assertEqual(back["from"], "c1@osprey")
        self.assertEqual(huddle_cross.group_of(back, self.path), out["id"])
        self.assertIsNone(huddle_cross.group_of(dict(back, **{"from": "eng@osprey"}), self.path))


if __name__ == "__main__":
    unittest.main()
