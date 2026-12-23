"""P23-81 S2: join, leave and the guest_* tools on the switchboard's POST /mcp, against a fake room that answers /guest/claim and
/guest/mcp. The room is the authority; what this proves is the session matrix, the binding, the relay and that no token reaches
the app."""
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from room import attest, canon_sessions, claude_knock, guest, peer, switchboard_canon, switchboard_guest
from room.tests.test_switchboard_canon import Server

TOKEN = "s3cret-guest-token"
SESSION = "11111111-2222-3333-4444-555555555555"


class FakeRoom:
    """claim: 200 for the guest design, else 403. mcp: needs X-Room-Guest + the bearer, else 403; echoes the tool call it got."""

    def __init__(self, test):
        self.claims, self.calls, self.refuse_mcp = [], [], False
        self.proofs, self.recipient, self.proof_token = [], "osprey", TOKEN       # /guest/prove: whose room it claims to be, and its secret
        self.echo, self.tool_error, self.mcp_status, self.wake_echo, self.claim_fail = True, False, None, None, None
        room = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"          # a proof and the call travel on one connection

            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                status, out = 200, {}
                if self.path == "/guest/prove":
                    room.proofs.append(body)
                    key = attest.derive(room.proof_token)
                    out = attest.answer(key, attest.GUEST_CALL, body["guest"], room.recipient, self.server.server_address[1], body["nonce"])
                elif self.path == "/guest/claim":
                    room.claims.append((body, self.headers.get("Origin")))
                    ok = body.get("guest") == "design"
                    named = {"name": "design", **({"wake": room.wake_echo} if room.wake_echo else {})}
                    status, out = (200, named if room.echo else {}) if ok else (403, {"error": "join refused"})
                    if room.claim_fail:
                        status, out = room.claim_fail
                elif self.path == "/guest/mcp":
                    room.calls.append((self.headers.get("X-Room-Guest"), self.headers.get("Authorization"), body))
                    if room.refuse_mcp or self.headers.get("Authorization") != f"Bearer {TOKEN}":
                        status, out = 403, {"error": "no"}
                    elif room.mcp_status:
                        status, out = room.mcp_status, {"error": "boom"}
                    else:
                        out = {"jsonrpc": "2.0", "id": body["id"],
                               "result": {"content": [{"type": "text", "text": "ok " + body["params"]["name"]}],
                                          "isError": room.tool_error}}
                data = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/guest/mcp"


class Guests(Server):
    def setUp(self):
        switchboard_guest._clients.clear()
        self.addCleanup(switchboard_guest._clients.clear)
        self.room = FakeRoom(self)
        tmp = Path(tempfile.mkdtemp())
        (tmp / "design.token").write_text(TOKEN, encoding="utf-8")
        self.tokens = tmp
        self.rooms = {"osprey": (self.room.url, tmp), "other": (self.room.url, tmp)}

        def locate(room_id):
            if room_id not in self.rooms:
                raise guest.GuestError(f"room.guest: ROOM_ID {room_id!r} is not a room")
            return self.rooms[room_id]
        patch = mock.patch.object(guest, "locate", locate)
        patch.start()
        self.addCleanup(patch.stop)
        # The join's process lookup: no real TCP table or process tree. `ancestor` is what the nearest-vendor walk found
        # (pid, start, image) or the reason it found none; the walk itself is pinned in test_peer.
        self.ancestor = "no claude.exe/codex.exe above this connection"
        self.sessions = Path(tempfile.mkdtemp())
        for target, name, value in ((peer, "owner_pid", lambda client, server: 1111),
                                    (peer, "vendor_ancestor", lambda pid, images: self.ancestor),
                                    (claude_knock, "SESSIONS", self.sessions)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.start()
        self.now = [time.time()]                    # the session store's clock, moved by the TTL tests
        switchboard_canon.STORE.clock = lambda: self.now[0]
        status, _, body = self.rpc("initialize", {"protocolVersion": "2025-06-18"})
        self.sid, self.cred = self.last_headers["Mcp-Session-Id"], json.loads(body)["result"]["_meta"]["tsarCanonCredential"]

    def held(self, sid=None):
        """The {room: guest} saved in a session's record (what the store holds, not this module's memory)."""
        return switchboard_canon.STORE.get(sid or self.sid).get(switchboard_guest.BINDINGS, {})

    def restart(self):
        """A switchboard restart: a new store over the same two files, and the module's memory gone."""
        switchboard_guest._clients.clear()
        switchboard_canon.STORE = canon_sessions.SessionStore(self.state_path, self.verifier_path, clock=lambda: self.now[0])

    def call(self, name, sid=True, cred=True, **args):
        headers = {**({"Mcp-Session-Id": self.sid} if sid else {}), **({"Authorization": f"Bearer {self.cred}"} if cred else {})}
        status, _, body = self.rpc("tools/call", {"name": name, "arguments": args}, headers=headers)
        return status, json.loads(body)

    def text(self, name, **args):
        status, out = self.call(name, **args)
        self.assertEqual(status, 200)
        return out["result"]["isError"], out["result"]["content"][0]["text"]

    def join(self, room="osprey", **extra):
        return self.text("join", room=room, guest="design", **extra)

    def test_the_tool_list_ends_with_join_leave_and_every_guest_tool_with_an_optional_room(self):
        _, _, body = self.rpc("tools/list")
        names = [t["name"] for t in json.loads(body)["result"]["tools"]]
        ours = ["join", "leave", *[f"guest_{n}" for n in switchboard_guest.GuestRoom.TOOLS]]
        self.assertEqual(names[-len(ours):], ours)
        say = next(t for t in json.loads(body)["result"]["tools"] if t["name"] == "guest_say")
        self.assertIn("room", say["inputSchema"]["properties"])
        self.assertNotIn("room", say["inputSchema"]["required"])

    def test_these_tools_need_the_verified_session_like_boot_does(self):
        self.assertEqual(self.call("join", sid=False, cred=False, room="osprey", guest="design")[0], 400)
        self.assertEqual(self.call("join", cred=False, room="osprey", guest="design")[0], 403)
        self.assertEqual(self.call("guest_say", cred=False, to="room", body="x")[0], 403)
        self.assertEqual(self.room.claims, [])

    def test_join_claims_at_the_room_with_no_origin_and_binds_this_session(self):
        err, text = self.join()
        self.assertFalse(err)
        self.assertIn("joined room osprey as guest design", text)
        body, origin = self.room.claims[0]
        self.assertEqual((sorted(body), body["guest"], body["wake"]["kind"], origin), (["guest", "wake"], "design", "unarmed", None))
        self.assertEqual(self.held(), {"osprey": "design"})
        saved = (self.state_path.read_text(encoding="utf-8") + self.verifier_path.read_text(encoding="utf-8"))
        for secret in (TOKEN, self.cred):
            self.assertNotIn(secret, saved, "the record holds names only")

    def record(self, pid=777, **over):
        (self.sessions / f"{pid}.json").write_text(json.dumps({"pid": pid, "procStart": 555, "sessionId": SESSION, **over}), encoding="utf-8")

    def test_a_claude_ancestor_with_a_matching_record_sends_the_derived_wake_and_the_guest_passes_no_id(self):
        self.ancestor = (777, 555, "claude.exe")
        self.record()
        self.join()
        self.assertEqual(self.room.claims[0][0]["wake"], {"kind": "claude_remote", "session": SESSION, "pid": 777, "proc_start": 555})
        for key in ("session", "vendor"):
            err, text = self.text("join", room="osprey", guest="design", **{key: SESSION})
            self.assertTrue(err, key)
            self.assertIn(key, text)
        self.assertEqual(len(self.room.claims), 1, "a refused join call reaches the room never")

    def test_a_record_that_is_not_that_process_or_is_missing_is_unarmed_with_the_reason(self):
        self.ancestor = (777, 555, "claude.exe")
        for label, setup in (("another start time", lambda: self.record(procStart=556)), ("another pid", lambda: self.record(pid=778)),
                             ("no record", lambda: None), ("no session id", lambda: self.record(sessionId=7)),
                             ("not a UUID", lambda: self.record(sessionId="Session-ABC")),
                             ("upper-case UUID", lambda: self.record(sessionId="ABCDEF12-2222-3333-4444-555555555555"))):
            with self.subTest(label):
                for f in self.sessions.glob("*.json"):
                    f.unlink()
                setup()
                self.room.claims.clear()
                self.join()
                wake = self.room.claims[0][0]["wake"]
                self.assertEqual(wake["kind"], "unarmed")
                self.assertIn("no Claude Code session record matches process 777", wake["why"])

    def test_no_process_a_codex_ancestor_and_no_claude_ancestor_are_each_named(self):
        self.join()
        self.assertIn("no claude.exe/codex.exe above", self.room.claims[-1][0]["wake"]["why"])
        self.ancestor = (5, 6, "codex.exe")
        self.record(pid=5, procStart=6)             # even a matching Claude-shaped record at the Codex pid arms nothing
        self.join()
        self.assertIn("passing its thread id to join", self.room.claims[-1][0]["wake"]["why"])
        with mock.patch.object(peer, "owner_pid", lambda client, server: None):
            self.join()
        self.assertIn("no single process owns this MCP connection", self.room.claims[-1][0]["wake"]["why"])
        self.assertEqual(switchboard_guest._proof(mock.Mock(client_port=None))["kind"], "unarmed")

    def test_a_codex_ancestor_with_a_thread_claims_codex_queue_and_the_room_is_left_to_check_it(self):
        self.ancestor = (5, 6, "codex.exe")
        self.join(thread=SESSION)
        self.assertEqual(self.room.claims[0][0]["wake"], {"kind": "codex_queue", "thread": SESSION})

    def test_a_thread_never_changes_what_a_claude_ancestor_claims(self):
        self.ancestor = (777, 555, "claude.exe")
        self.record()
        self.join(thread="99999999-2222-3333-4444-555555555555")
        self.assertEqual(self.room.claims[0][0]["wake"], {"kind": "claude_remote", "session": SESSION, "pid": 777, "proc_start": 555})

    def test_a_thread_that_is_not_a_lowercase_uuid_or_rides_an_opt_out_is_refused_before_any_claim(self):
        self.ancestor = (5, 6, "codex.exe")
        for extra in ({"thread": "ABCDEF12-2222-3333-4444-555555555555"}, {"thread": 7}, {"thread": ""}, {"thread": SESSION, "wake": "none"},
                      {"thread": SESSION, "wake": "self_armed"}):
            with self.subTest(extra=extra):
                err, text = self.join(**extra)
                self.assertTrue(err)
                self.assertIn("thread", text)
        self.assertEqual((self.room.claims, self.held()), ([], {}))

    def test_the_join_description_names_both_vendors_wakes_and_the_thread(self):
        """P40-2: the tool a Codex guest reads says the auto wake covers a Codex thread when `thread` is passed."""
        join = next(t for t in switchboard_guest.tools_list() if t["name"] == "join")
        props = join["inputSchema"]["properties"]
        self.assertIn("Claude Code session", props["wake"]["description"])
        self.assertIn("Codex thread when thread is passed", props["wake"]["description"])
        self.assertIn("Codex guests only", props["thread"]["description"])

    def test_an_opt_out_never_consults_the_process_tree(self):
        self.room.wake_echo = {"armed": False, "kind": "none", "reason": None, "effective": {"kind": "none"}}
        with mock.patch.object(peer, "owner_pid", side_effect=AssertionError("looked")):
            err, text = self.join(wake="none")
        self.assertFalse(err)
        self.assertEqual(self.room.claims[0][0]["wake"], {"kind": "none"})
        self.assertIn("wake set as you asked", text)

    def test_an_opt_out_the_room_could_not_save_says_not_applied_and_names_the_wake_in_force(self):
        self.room.wake_echo = {"armed": False, "kind": "none", "reason": "the wake could not be saved (disk)",
                               "effective": {"kind": "claude_remote", "session": SESSION}}
        text = self.join(wake="none")[1]
        self.assertIn(f"wake NOT applied: the wake could not be saved (disk). In force: the room knocks your Claude Code session {SESSION[:8]}", text)
        self.assertNotIn("as you asked", text)

    def test_a_room_that_refuses_the_claim_says_why_bounded_and_leaks_nothing_else(self):
        for fail, words in (((400, {"detail": "/guest/claim takes guest and optionally wake"}), "(400): /guest/claim takes guest and optionally wake"),
                            ((400, {"detail": "x" * 500}), "(400): " + "x" * 200), ((500, {"error": "boom"}), "(500)"),
                            ((400, {"detail": "d", "token": "SENTINEL-TOKEN", "error": "SENTINEL-RAW"}), "(400): d")):
            with self.subTest(fail=fail[0]):
                self.room.claim_fail = fail
                err, text = self.join()
                self.assertTrue(err)
                self.assertIn(words, text)
                self.assertNotIn("x" * 201, text)
                for leak in ("SENTINEL", "boom", TOKEN):          # the room's other fields and the guest token never come through
                    self.assertNotIn(leak, text)
        self.room.claim_fail = (403, {"detail": "room said which names exist"})
        self.assertEqual(self.join(), (True, "join refused"), "a 401/403 stays the one generic text")
        self.assertEqual(self.held(), {})

    # ---- the key-names line: which names the client sent, never a value, a length or a count
    def join_with(self, init=None, join_meta=None, drop_session=False):
        """A fresh session whose initialize carries `init` params, then a join whose tools/call carries `join_meta` as params._meta."""
        status, _, body = self.rpc("initialize", {"protocolVersion": "2025-06-18", **(init or {})})
        sid, cred = self.last_headers["Mcp-Session-Id"], json.loads(body)["result"]["_meta"]["tsarCanonCredential"]
        if drop_session:
            switchboard_guest._clients.pop(sid)
        params = {"name": "join", "arguments": {"room": "osprey", "guest": "design"}}
        if join_meta is not None:
            params["_meta"] = join_meta
        status, _, body = self.rpc("tools/call", params, headers={"Mcp-Session-Id": sid, "Authorization": f"Bearer {cred}"})
        self.assertEqual(status, 200)
        return json.loads(body)["result"]["content"][0]["text"]

    def test_the_join_reply_names_the_keys_the_client_sent_and_never_a_value(self):
        text = self.join_with({"clientInfo": {"name": "SENTINEL-NAME", "version": "SENTINEL-VER", "zthread": 1},
                               "capabilities": {"roots": {"SENTINEL-NESTED": 1}}, "_meta": {"progressToken": "SENTINEL-TOK"}},
                              join_meta={"x-turn": {"SENTINEL-DEEP": 1}, "session": "SENTINEL-SESSION"})
        self.assertIn('initialize clientInfo ["name", "version", "zthread"], capabilities ["roots"], _meta ["progressToken"]', text)
        self.assertIn('this join\'s _meta ["session", "x-turn"]', text)
        self.assertNotIn("SENTINEL", text)
        self.assertNotIn("tsarCanonCredential", text, "the answer's _meta carries the credential; only the incoming one is read")

    def test_absent_or_non_object_parts_and_an_unseen_session_are_said_honestly(self):
        self.assertIn("clientInfo none or not an object, capabilities none or not an object, _meta none or not an object; this join's "
                      "_meta none or not an object", self.join_with({"clientInfo": "codex", "capabilities": [1]}))
        text = self.join_with({"clientInfo": {"name": "a"}}, drop_session=True)
        self.assertIn("initialize keys unavailable; this join's _meta none or not an object", text)

    def test_names_are_capped_cut_and_only_strings(self):
        long = {f"k{i:02d}" + "x" * 60: i for i in range(25)}
        names = switchboard_guest._names(long)
        self.assertEqual((len(names), names[-1]), (switchboard_guest.NAMES_MAX + 1, "..."))
        self.assertTrue(all(len(n) <= switchboard_guest.NAME_LEN for n in names[:-1]))
        self.assertEqual(switchboard_guest._names({1: "x", "a": 2}), ["a"])
        self.assertEqual([switchboard_guest._names(v) for v in (None, "s", [1], 5)], [None] * 4)

    def test_only_the_newest_sessions_are_kept(self):
        for n in range(switchboard_guest.SIDS_MAX + 5):
            switchboard_guest.note_client(f"s{n}", {"params": {"clientInfo": {"name": "x"}}})
        self.assertEqual(len(switchboard_guest._clients), switchboard_guest.SIDS_MAX)
        self.assertNotIn("s0", switchboard_guest._clients)
        self.assertIn(f"s{switchboard_guest.SIDS_MAX + 4}", switchboard_guest._clients)
        switchboard_guest.note_client("bad", {"params": "nope"})
        switchboard_guest.note_client("bad", None)
        self.assertNotIn("bad", switchboard_guest._clients)

    def test_a_bad_wake_value_is_refused_before_any_claim(self):
        err, text = self.join(wake="codex_queue")
        self.assertTrue(err)
        self.assertIn("wake", text)
        self.assertEqual((self.room.claims, self.held()), ([], {}))

    def test_the_join_text_is_the_rooms_answer_not_this_modules_belief(self):
        armed = {"armed": True, "kind": "claude_remote", "reason": None, "effective": {"kind": "claude_remote", "session": SESSION}}
        kept = {"armed": False, "kind": "unarmed", "reason": "the session has no Remote Control",
                "effective": {"kind": "claude_remote", "session": SESSION}}
        bare = {"armed": False, "kind": "unarmed", "reason": "no claude.exe above", "effective": {"kind": "self_armed"}}
        for echo, words in ((armed, f"wake armed: the room knocks your Claude Code session {SESSION[:8]}.."),
                            (kept, f"wake NOT armed: the session has no Remote Control. In force: the room knocks your Claude Code session {SESSION[:8]}"),
                            (bare, "wake NOT armed: no claude.exe above. In force: you are self-armed"), (None, "the room reported none")):
            with self.subTest(words=words):
                self.room.wake_echo = echo
                self.assertIn(words, self.join()[1])

    def test_the_join_text_warns_only_when_the_room_found_no_rollout(self):
        queued = {"armed": True, "kind": "codex_queue", "reason": None, "effective": {"kind": "codex_queue", "thread": SESSION}}
        for echo, warned in ((queued, False), ({**queued, "no_rollout": True}, True)):
            with self.subTest(warned=warned):
                self.room.wake_echo = echo
                text = self.join()[1]
                self.assertIn("wake armed: the room queues a line on your Codex thread", text)
                self.assertEqual("No local Codex session file was found" in text, warned, text)

    def test_a_refused_claim_is_one_text_and_binds_nothing(self):
        err, text = self.text("join", room="osprey", guest="nobody")
        self.assertEqual((err, text), (True, "join refused"))
        self.assertEqual(self.held(), {})

    def test_join_to_an_unknown_room_or_a_bad_call_is_named(self):
        self.assertEqual(self.text("join", room="nope", guest="design")[0], True)
        err, text = self.text("join", room="osprey", guest="design", extra=1)
        self.assertTrue(err)
        self.assertIn("extra", text)
        err, text = self.text("join", room="osprey", guest="design", code="TSAR-JOIN-ABCD2345")
        self.assertTrue(err)
        self.assertIn("refused: code", text, "an old prompt's code is refused by name, and nothing reaches the room")
        self.assertEqual(self.room.claims, [])
        err, text = self.text("join", room="osprey")
        self.assertIn("guest", text)
        self.assertEqual(self.held(), {})

    def test_a_claim_with_no_token_file_binds_nothing(self):
        (self.tokens / "design.token").unlink()
        err, text = self.join()
        self.assertTrue(err)
        self.assertIn("no token", text)
        self.assertEqual(self.held(), {})

    def test_two_sessions_bound_to_one_guest_both_relay_and_neither_displaces_the_other(self):
        self.join()
        _, _, body = self.rpc("initialize", {"protocolVersion": "2025-06-18"})
        second = self.last_headers["Mcp-Session-Id"]
        headers = {"Mcp-Session-Id": second, "Authorization": f"Bearer {json.loads(body)['result']['_meta']['tsarCanonCredential']}"}
        _, _, body = self.rpc("tools/call", {"name": "join", "arguments": {"room": "osprey", "guest": "design"}}, headers=headers)
        self.assertFalse(json.loads(body)["result"]["isError"])
        self.assertEqual((self.held(), self.held(second)), ({"osprey": "design"}, {"osprey": "design"}))
        self.assertEqual(self.text("guest_say", to="room", body="one"), (False, "ok say"))
        _, _, body = self.rpc("tools/call", {"name": "guest_say", "arguments": {"to": "room", "body": "two"}}, headers=headers)
        self.assertEqual(json.loads(body)["result"]["content"][0]["text"], "ok say")
        self.assertEqual([c[2]["params"]["arguments"]["body"] for c in self.room.calls], ["one", "two"])

    def test_a_guest_call_relays_with_the_guests_credential_and_strips_room(self):
        self.join()
        err, text = self.text("guest_say", to="room", body="hi")
        self.assertEqual((err, text), (False, "ok say"))
        guest_name, auth, sent = self.room.calls[-1]
        self.assertEqual((guest_name, auth), ("design", f"Bearer {TOKEN}"))
        self.assertEqual(sent["params"], {"name": "say", "arguments": {"to": "room", "body": "hi"}})
        err, text = self.text("guest_say", room="osprey", to="room", body="hi")
        self.assertEqual(self.room.calls[-1][2]["params"]["arguments"], {"to": "room", "body": "hi"})

    def test_the_token_never_reaches_the_app(self):
        _, _, listed = self.rpc("tools/list")
        out = [self.join(), self.text("guest_status"), self.text("guest_say", to="room", body="x")]
        self.assertNotIn(TOKEN, json.dumps(out) + listed.decode())

    def test_room_is_optional_for_one_binding_and_required_for_two(self):
        self.assertIn("joined no room", self.text("guest_status")[1])
        self.join()
        self.assertEqual(self.text("guest_status"), (False, "ok status"))
        self.join("other")
        err, text = self.text("guest_status")
        self.assertTrue(err)
        self.assertIn("name one as `room`", text)
        self.room.recipient = "other"                          # the one fake room answers as whichever room the call names
        self.assertEqual(self.text("guest_status", room="other"), (False, "ok status"))
        self.assertTrue(self.text("guest_status", room="elsewhere")[0])

    def test_a_binding_is_one_sessions_alone(self):
        self.join()
        _, _, body = self.rpc("initialize", {"protocolVersion": "2025-06-18"})
        other_sid, other_cred = self.last_headers["Mcp-Session-Id"], json.loads(body)["result"]["_meta"]["tsarCanonCredential"]
        status, _, body = self.rpc("tools/call", {"name": "guest_status", "arguments": {}},
                                   headers={"Mcp-Session-Id": other_sid, "Authorization": f"Bearer {other_cred}"})
        self.assertIn("joined no room", json.loads(body)["result"]["content"][0]["text"])

    def test_the_room_refusing_keeps_the_join_as_a_handle_and_never_as_access(self):
        self.join()
        self.room.refuse_mcp = True
        for _ in range(2):                              # no retry, no rejoin: every call goes to the room and is refused there
            err, text = self.text("guest_status")
            self.assertTrue(err)
            self.assertIn("is kept", text)
            self.assertNotIn("booting", text)
        self.assertEqual(self.held(), {"osprey": "design"})
        self.assertEqual(len(self.room.claims), 1)
        self.room.refuse_mcp = False
        self.assertEqual(self.text("guest_status"), (False, "ok status"))
        (self.tokens / "design.token").write_text("a-revoked-or-wrong-token", encoding="utf-8")
        self.assertTrue(self.text("guest_status")[0], "the room's own token check still refuses what the handle carries")
        self.assertEqual(self.held(), {"osprey": "design"})

    def test_a_200_claim_that_does_not_name_the_guest_binds_nothing(self):
        self.room.echo = False
        err, text = self.join()
        self.assertTrue(err)
        self.assertIn("without naming guest", text)
        self.assertEqual(self.held(), {})

    def test_only_a_transport_refusal_drops_the_binding(self):
        self.join()
        self.room.tool_error = True                     # a 200 whose tool result is an error: the guest stays bound
        self.assertEqual(self.text("guest_status"), (True, "ok status"))
        self.room.tool_error, self.room.mcp_status = False, 500        # the room failing is not the room refusing the guest
        self.assertTrue(self.text("guest_status")[0])
        self.assertEqual(self.held(), {"osprey": "design"})

    def test_a_vanished_token_keeps_the_binding_and_the_error_is_returned(self):
        self.join()
        (self.tokens / "design.token").unlink()
        err, text = self.text("guest_status")
        self.assertTrue(err)
        self.assertIn("no token", text)
        self.assertEqual(self.held(), {"osprey": "design"})
        (self.tokens / "design.token").write_text(TOKEN, encoding="utf-8")      # a transient failure heals with no new join
        self.assertEqual(self.text("guest_status"), (False, "ok status"))

    def test_leave_drops_only_the_binding_and_durably(self):
        self.join()
        self.join("other")
        self.assertEqual(self.text("leave", room="osprey"), (False, "left room osprey"))
        self.assertEqual(self.text("leave", room="osprey")[0], True)
        self.restart()
        self.assertEqual(self.held(), {"other": "design"})
        self.room.recipient = "other"
        self.assertEqual(self.text("guest_status"), (False, "ok status"))

    # ---- the binding survives a switchboard restart (orch#236)
    def test_the_same_session_and_credential_use_the_join_after_a_restart_with_no_new_prompt(self):
        self.join()
        self.restart()
        self.assertEqual(self.text("guest_status"), (False, "ok status"))
        self.assertEqual(len(self.room.claims), 1, "no second claim: nothing is asked of the room again")

    def test_guest_calls_keep_the_session_live_past_30_days_across_restarts_and_idle_30_days_expires_it(self):
        day = 24 * 3600
        self.join()
        for _ in range(4):                              # 4 x 20 days = 80 days from the join, never idle 30
            self.now[0] += 20 * day
            self.assertEqual(self.text("guest_status"), (False, "ok status"))
            self.restart()                              # the activity reached the file, not only memory
        self.assertEqual(self.held(), {"osprey": "design"})
        self.now[0] += 31 * day                         # idle past the TTL: the session is gone, the app joins again
        self.restart()
        status, out = self.call("guest_status")
        self.assertEqual((status, out["error"]["code"]), (404, -32001))
        self.assertEqual(len(self.room.claims), 1)

    def test_a_stranger_or_a_wrong_credential_gets_no_binding_after_a_restart(self):
        self.join()
        self.restart()
        self.assertEqual(self.call("guest_status", cred=False)[0], 403)
        wrong = {"Mcp-Session-Id": self.sid, "Authorization": "Bearer not-the-credential"}
        self.assertEqual(self.rpc("tools/call", {"name": "guest_status", "arguments": {}}, headers=wrong)[0], 403)
        _, _, body = self.rpc("initialize", {"protocolVersion": "2025-06-18"})      # a new session is a stranger to the join
        other = {"Mcp-Session-Id": self.last_headers["Mcp-Session-Id"],
                 "Authorization": f"Bearer {json.loads(body)['result']['_meta']['tsarCanonCredential']}"}
        _, _, body = self.rpc("tools/call", {"name": "guest_status", "arguments": {}}, headers=other)
        self.assertIn("joined no room", json.loads(body)["result"]["content"][0]["text"])
        self.assertEqual(self.room.calls, [], "nothing reached the room for any of them")

    def test_a_record_without_the_field_starts_empty_and_a_malformed_one_is_an_error(self):
        self.assertIn("joined no room", self.text("guest_status")[1])
        for bad in ([1], {"osprey": 5}, {5: "design"}, "design"):
            with self.subTest(bad=bad):
                switchboard_canon.STORE.update(self.sid, lambda rec, bad=bad: rec.__setitem__(switchboard_guest.BINDINGS, bad))
                err, text = self.text("guest_status")
                self.assertTrue(err)
                self.assertIn("cannot be read", text)
                self.assertNotIn("joined no room", text)
        self.assertEqual(self.room.calls, [])

    def test_a_save_failure_is_not_a_join_and_says_nothing_is_spent_so_join_again(self):
        with mock.patch.object(canon_sessions, "_write", side_effect=OSError("disk full")):
            err, text = self.join()
        self.assertTrue(err)
        self.assertIn("NOT joined", text)
        self.assertIn("Nothing is spent: call join again", text)
        self.assertNotIn("joined room osprey", text)
        self.assertEqual(self.held(), {})
        self.assertEqual(self.text("guest_status")[1], "this session has joined no room; call join first")

    def test_a_leave_that_cannot_save_says_so_and_keeps_the_join(self):
        self.join()
        with mock.patch.object(canon_sessions, "_write", side_effect=OSError("disk full")):
            err, text = self.text("leave", room="osprey")
        self.assertTrue(err)
        self.assertIn("not left", text)
        self.assertEqual(self.held(), {"osprey": "design"})

    def test_an_unknown_guest_tool_is_still_an_unknown_tool(self):
        status, out = self.call("guest_admin")
        self.assertEqual(out["result"]["content"][0]["text"], "Unknown tool: guest_admin")


if __name__ == "__main__":
    unittest.main()
