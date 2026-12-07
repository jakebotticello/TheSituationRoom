"""orch#53 S1b: POST /mcp on the switchboard, auth "loopback": only a local process that sends no Origin header, on the exact Host,
reaches the nine canon read tools; the route exists only behind the `canon` flag and the router registers "loopback" for nothing else."""
import http.client
import json
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from room import attest, canon_decls, canon_mcp, canon_pairs, canon_serve, canon_sessions, canon_trust, resolve, switchboard, switchboard_canon, switchboard_guest
from room.flags import SWITCHBOARD_KEYS, Flags
from room.tests.test_canon_decls import NOW, Moving


def flags(**on):
    values = {name: bool(on.get(name)) for name in SWITCHBOARD_KEYS}
    return Flags(values, {name: "test" for name in SWITCHBOARD_KEYS})


class Server(unittest.TestCase):
    def tempdir(self):
        """A temp folder removed when the test ends."""
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        return tmp.name

    def trust(self, tmp=None, ensure=True):
        """Point the canon trust key at a temp folder (never the real secret folder); mint the key there unless `ensure` is false."""
        self.trust_dir = Path(tmp or self.tempdir()) / "trust"
        patch = mock.patch.object(canon_trust, "directory", lambda: self.trust_dir)
        patch.start()
        self.addCleanup(patch.stop)
        if ensure:
            canon_trust.ensure()

    def start(self, canon=True, trust=True):
        tmp = Path(self.tempdir())
        if trust:
            self.trust(tmp)
        self.state_path, self.verifier_path = tmp / "state" / "canon_sessions.json", tmp / "secret" / "canon_verifiers.json"
        patch = mock.patch.object(switchboard_canon, "_default_store",
                                  lambda: canon_sessions.SessionStore(self.state_path, self.verifier_path))
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(canon_serve.STAMP.__setitem__, 0, canon_serve.STAMP[0])
        self.addCleanup(canon_serve.DECL_STAMP.__setitem__, 0, canon_serve.DECL_STAMP[0])
        srv = switchboard.Switchboard(port=0, flags=flags(canon=canon))
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.port = srv.server_address[1]
        return srv

    def post(self, body, headers=None, host=None, method="POST", path="/mcp"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        hdrs = {"Content-Type": "application/json", "Host": host or f"127.0.0.1:{self.port}", **(headers or {})}
        conn.request(method, path, body=data if method != "GET" else None, headers=hdrs)
        resp = conn.getresponse()
        self.last_headers = dict(resp.getheaders())
        return resp.status, resp.getheader("Allow"), resp.read()

    def rpc(self, method, params=None, **kw):
        return self.post({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, **kw)



class Mcp(Server):
    def test_a_local_process_without_origin_lists_and_calls_the_nine_tools(self):
        self.start()
        status, _, body = self.rpc("tools/list")
        self.assertEqual(status, 200)
        self.assertEqual([t["name"] for t in json.loads(body)["result"]["tools"]],
                         [*sorted(canon_mcp.TOOLS), *(t["name"] for t in switchboard_guest.tools_list())])
        status, _, body = self.rpc("tools/call", {"name": "now", "arguments": {}})
        self.assertEqual((status, json.loads(body)["result"]["isError"]), (200, False))

    def test_any_origin_header_is_refused_before_the_body_is_read(self):
        self.start()
        for origin in ("http://evil.example", "http://127.0.0.1:1", "", "null"):
            with self.subTest(origin=origin):
                status, _, body = self.rpc("tools/list", headers={"Origin": origin})
                self.assertEqual(status, 403)
                self.assertNotIn(b"tools", body)

    def test_the_host_must_be_this_machine(self):
        self.start()
        self.assertEqual(self.rpc("tools/list", host="evil.example")[0], 421)
        self.assertEqual(self.rpc("tools/list", host=f"localhost:{self.port}")[0], 200)

    def test_bad_json_is_refused_by_name(self):
        self.start()
        status, _, body = self.post(b"{not json")
        self.assertEqual((status, json.loads(body)["error"]["code"]), (400, -32700))

    def test_a_notification_gets_202_and_a_get_is_405(self):
        self.start()
        status, _, body = self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((status, body), (202, b""))
        status, allow, _ = self.post(b"", method="GET")
        self.assertEqual((status, allow), (405, "POST"))

    def test_an_unknown_or_room_tool_is_an_error_result_not_a_registry_call(self):
        self.start()
        for name in ("say", "inbox"):
            with self.subTest(tool=name):
                status, _, body = self.rpc("tools/call", {"name": name, "arguments": {}})
                result = json.loads(body)["result"]
                self.assertTrue(status == 200 and result["isError"] and result["content"][0]["text"] == f"Unknown tool: {name}")

    def test_the_flag_off_means_no_route(self):
        self.start(canon=False)
        self.assertEqual(self.rpc("tools/list")[0], 404)


class Sessions(Server):
    """S2a: the matrix in switchboard_canon's docstring, row by row. No session tool exists yet, so a verified call to one is an
    unknown-tool result: what the matrix decides is whether the call is admitted."""

    def session(self):
        status, _, body = self.rpc("initialize", {"protocolVersion": "2025-06-18"})
        self.assertEqual(status, 200)
        return self.last_headers["Mcp-Session-Id"], json.loads(body)["result"]["_meta"]["tsarCanonCredential"]

    def headers(self, sid, credential):
        return {**({"Mcp-Session-Id": sid} if sid else {}), **({"Authorization": f"Bearer {credential}"} if credential else {})}

    def call(self, name, sid=None, credential=None, **args):
        return self.rpc("tools/call", {"name": name, "arguments": args}, headers=self.headers(sid, credential))

    def last_tool(self, sid):
        return switchboard_canon.STORE.state[sid]["last_tool"]

    def test_initialize_issues_a_sid_header_and_one_credential_and_the_files_hold_only_the_verifier(self):
        self.start()
        sid, credential = self.session()
        self.assertNotEqual(sid, credential)
        state, verifiers = self.state_path.read_text(), self.verifier_path.read_text()
        self.assertIn(sid, state)
        self.assertNotIn(credential, state + verifiers)
        self.assertEqual(json.loads(verifiers)[sid], canon_sessions._digest(credential))

    def test_no_sid_no_credential_reads_run_and_session_tools_are_400_even_with_a_credential(self):
        self.start()
        self.assertEqual(self.call("now")[0], 200)
        self.assertEqual(self.call("boot")[0], 400)
        self.assertEqual(self.call("anchor", credential="x")[0], 400)            # a sid is never derived from a credential
        self.assertEqual(self.call("now", credential="x")[0], 200)

    def test_an_unknown_sid_is_404_for_every_call_so_the_client_reinitializes(self):
        self.start()
        for name in ("now", "boot"):
            self.assertEqual(self.call(name, sid="nope", credential="x")[0], 404)
        self.assertEqual(self.rpc("tools/list", headers={"Mcp-Session-Id": "nope"})[0], 404)

    def test_a_known_sid_without_its_credential_reads_without_a_stamp_and_session_tools_are_403(self):
        self.start()
        sid, _ = self.session()
        self.assertEqual(self.call("now", sid=sid)[0], 200)
        self.assertIsNone(self.last_tool(sid))
        self.assertEqual(self.call("boot", sid=sid)[0], 403)

    def test_a_wrong_credential_is_403_keeps_the_session_and_stamps_nothing(self):
        self.start()
        sid_a, cred_a = self.session()
        _, cred_b = self.session()
        for name in ("now", "boot"):
            self.assertEqual(self.call(name, sid=sid_a, credential="wrong")[0], 403)
            self.assertEqual(self.call(name, sid=sid_a, credential=cred_b)[0], 403)      # B's credential with A's sid
        self.assertIsNone(self.last_tool(sid_a))
        self.assertEqual(self.call("now", sid=sid_a, credential=cred_a)[0], 200)

    def test_the_right_credential_stamps_only_its_own_session(self):
        self.start()
        sid_a, cred_a = self.session()
        sid_b, _ = self.session()
        self.call("now", sid=sid_a, credential=cred_a)
        self.call("version", sid=sid_a, credential=cred_a)
        self.assertEqual((self.last_tool(sid_a), self.last_tool(sid_b)), ("version", None))

    def test_a_session_tool_sid_argument_must_be_the_verified_sid(self):
        self.start()
        sid_a, cred_a = self.session()
        sid_b, _ = self.session()
        _, _, body = self.rpc("tools/call", {"name": "anchor", "arguments": {"sid": sid_b}}, headers=self.headers(sid_a, cred_a))
        self.assertEqual(json.loads(body)["error"]["code"], -32602)

    def decls(self):
        """A declaration store with the marker set and every room reporting the new path, bound for the route."""
        folder = Path(tempfile.mkdtemp())
        decls = canon_decls.Decls(folder, rooms_off=lambda path: [])
        decls.marker.write_bytes(b"")
        for patch in (mock.patch.object(canon_decls, "STORE", [decls]), mock.patch.object(canon_decls, "relay_root", lambda: None)):
            patch.start()
            self.addCleanup(patch.stop)
        return decls

    def test_declare_and_undeclare_are_session_tools_with_the_boot_rows_of_the_matrix(self):
        self.start()
        sid, credential = self.session()
        for name in ("declare", "undeclare"):
            with self.subTest(tool=name):
                self.assertEqual(self.call(name)[0], 400)                                  # no sid
                self.assertEqual(self.call(name, credential="x")[0], 400)
                self.assertEqual(self.call(name, sid="nope", credential="x")[0], 404)
                self.assertEqual(self.call(name, sid=sid)[0], 403)                         # known sid, no credential
                self.assertEqual(self.call(name, sid=sid, credential="wrong")[0], 403)

    def test_declare_binds_to_the_verified_caller_and_undeclare_may_name_another_sid(self):
        self.start()
        decls = self.decls()
        sid_a, cred_a = self.session()
        sid_b, cred_b = self.session()
        tool = lambda name, caller, **args: json.loads(self.rpc("tools/call", {"name": name, "arguments": args}, headers=self.headers(*caller))[2])
        self.assertEqual(tool("declare", (sid_a, cred_a), sid=sid_b, arc="P_one")["error"]["code"], -32602)       # the gate: another sid
        done = tool("declare", (sid_a, cred_a), arc="P_one", seat="cc", instance="cc1")["result"]
        self.assertFalse(done["isError"])
        self.assertIn(f"===== DECLARED · {sid_a} =====", done["content"][0]["text"])
        self.assertEqual(list(decls.read()), [sid_a])
        gone = tool("undeclare", (sid_b, cred_b), sid=sid_a)["result"]                                             # b retires a's seat
        self.assertIn(f"===== UNDECLARED · {sid_a} =====", gone["content"][0]["text"])
        self.assertEqual(decls.read()[sid_a]["decl"]["undeclared_by"], sid_b)

    def liveness(self, wired):
        """declare on one session, three hours pass, that session makes an authenticated fetch, and an anonymous reader asks pairs
        (pairs stamps its own caller, so a same-sid reader would show pairs). -> the declared seat's row on the board."""
        self.start()
        self.decls()
        base = Path(tempfile.mkdtemp())
        (base / "relay" / "P_one" / "inbox").mkdir(parents=True)
        for patch in (mock.patch.object(canon_decls, "relay_root", lambda: base / "relay"),
                      mock.patch.object(canon_decls, "datetime", Moving), mock.patch.object(canon_pairs, "datetime", Moving),
                      mock.patch.object(canon_pairs, "CLAUDE_REGISTRY_ROOT", base / "claude"),
                      mock.patch.object(canon_pairs, "CODEX_SESSIONS_ROOT", base / "codex"),
                      mock.patch.object(canon_pairs, "CC_PROJECTS_ROOT", base / "projects"),
                      mock.patch.object(canon_pairs, "DOORBELL_HEARTBEAT", base / "no_heartbeat.json")):
            patch.start()
            self.addCleanup(patch.stop)
        if not wired:
            canon_serve.DECL_STAMP[0] = lambda tool: None
        Moving.at = NOW
        sid, credential = self.session()
        tool = lambda tool_name, **args: json.loads(self.rpc("tools/call", {"name": tool_name, "arguments": args},
                                                              headers=self.headers(sid, credential))[2])["result"]
        self.assertFalse(tool("declare", arc="P_one", seat="cc", instance="cc1")["isError"])
        Moving.at = NOW + timedelta(hours=3)
        tool("fetch", group="nogroup", name="x.md")
        _, _, body = self.rpc("tools/call", {"name": "pairs", "arguments": {"fmt": "json"}})
        result = json.loads(body)["result"]
        self.assertFalse(result["isError"])
        row = json.loads(result["content"][0]["text"])["rows"][0]
        return row["cw"][0], row["flags"]

    def test_a_declared_seats_later_calls_keep_it_alive_on_the_board(self):
        seat, flags = self.liveness(wired=True)
        self.assertEqual((seat["last_tool"], seat["last_call_utc"]), ("fetch", "2026-10-19T18:00:00Z"))
        self.assertNotIn("STALE-CW>2h", flags)

    def test_unwired_the_same_sequence_goes_stale_so_the_pin_bites(self):
        seat, flags = self.liveness(wired=False)
        self.assertEqual(seat["last_tool"], "declare")
        self.assertIn("STALE-CW>2h", flags)

    def test_a_refused_write_is_an_error_result_naming_why(self):
        self.start()
        decls = self.decls()
        decls.marker.unlink()
        sid, credential = self.session()
        _, _, body = self.call("declare", sid=sid, credential=credential, arc="P_one")
        result = json.loads(body)["result"]
        self.assertTrue(result["isError"] and "decls_moved marker is absent" in result["content"][0]["text"])

    def test_two_interleaved_sessions_never_see_each_others_context_even_after_a_raising_tool(self):
        self.start()
        sessions = [self.session() for _ in range(2)]
        seen = []

        def tool(tag):
            seen.append((tag, canon_sessions.CURRENT.get()))             # the request's own sid against the context it saw
            raise ValueError("boom")

        def go(sid, credential):
            for _ in range(20):
                self.call("now", sid=sid, credential=credential, tag=sid)

        with mock.patch.dict(canon_mcp.TOOLS, {"now": tool}):
            threads = [threading.Thread(target=go, args=s) for s in sessions]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(seen), 40)
        self.assertTrue(all(tag == current for tag, current in seen))
        self.assertEqual({tag for tag, _ in seen}, {sid for sid, _ in sessions})
        self.assertIsNone(canon_sessions.CURRENT.get())

    def test_the_default_verifier_file_is_inside_the_secret_fence_and_the_state_file_is_not(self):
        store = switchboard_canon._default_store()
        self.assertTrue(any(resolve.inside(resolve.real(str(store.verifier_path)), root) for root in resolve.secret_roots()))
        self.assertFalse(any(resolve.inside(resolve.real(str(store.state_path)), root) for root in resolve.secret_roots()))

    def fail_writes_to(self, path):
        real = canon_sessions._write

        def write(target, data):
            if target == path:
                raise OSError("disk full")
            real(target, data)
        patch = mock.patch.object(canon_sessions, "_write", write)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_failed_state_write_issues_no_credential(self):
        self.start()
        self.fail_writes_to(self.state_path)
        status, _, body = self.rpc("initialize", {})
        self.assertEqual(status, 500)
        self.assertNotIn(b"tsarCanonCredential", body)
        self.assertFalse(self.verifier_path.exists())

    def test_a_failed_verifier_write_issues_no_credential_and_the_orphan_state_is_404_after_a_restart(self):
        self.start()
        self.fail_writes_to(self.verifier_path)
        status, _, body = self.rpc("initialize", {})
        self.assertEqual(status, 500)
        self.assertNotIn(b"tsarCanonCredential", body)
        sid = next(iter(json.loads(self.state_path.read_text())))                 # the state record landed first
        restarted = canon_sessions.SessionStore(self.state_path, self.verifier_path)
        self.assertEqual(restarted.check(sid, "anything"), "unknown")

    def test_a_restart_with_an_orphan_verifier_or_an_expired_session_is_404(self):
        self.start()
        live = {"created": 0, "last_seen": 1e12, "last_tool": None}
        self.state_path.parent.mkdir(parents=True)
        self.verifier_path.parent.mkdir(parents=True)
        self.state_path.write_text(json.dumps({"orphan_state": live, "expired": {**live, "last_seen": 0}}))
        self.verifier_path.write_text(json.dumps({"orphan_verifier": "x" * 64, "expired": "x" * 64}))
        for sid in ("orphan_state", "orphan_verifier", "expired"):
            with self.subTest(sid=sid):
                self.assertEqual(self.call("now", sid=sid, credential="x")[0], 404)

    def test_a_failed_stamp_write_fails_the_tool_call_by_name(self):
        self.start()
        sid, credential = self.session()
        switchboard_canon.STORE.clock = lambda: 1e12                              # past the persist interval, still live
        switchboard_canon.STORE.state[sid]["last_seen"] = 1e12
        self.fail_writes_to(self.state_path)
        status, _, body = self.call("now", sid=sid, credential=credential)
        result = json.loads(body)["result"]
        self.assertTrue(status == 200 and result["isError"] and "session store could not save" in result["content"][0]["text"])

    def test_a_corrupt_file_fails_loud_and_is_not_replaced(self):
        self.start()
        self.state_path.parent.mkdir(parents=True)
        self.state_path.write_text("{not json")
        status, _, body = self.rpc("initialize", {})
        self.assertEqual(status, 500)
        self.assertNotIn(b"tsarCanonCredential", body)
        self.assertEqual(self.state_path.read_text(), "{not json")
        self.assertEqual(self.call("now", sid="x")[0], 500)


class Prove(Server):
    """G81 Track D: POST /mcp/prove, the canon session's proof (attest.CANON_SESSION), over a real switchboard and attest.request."""

    def session(self):
        status, _, body = self.rpc("initialize", {"protocolVersion": "2025-06-18"})
        self.assertEqual(status, 200)
        return self.last_headers["Mcp-Session-Id"], json.loads(body)["result"]["_meta"]["tsarCanonCredential"]

    def go(self, sid, credential, **over):
        args = dict(token=attest.derive(credential), direction=attest.CANON_SESSION, sender=sid, recipient="switchboard",
                    prove_path="/mcp/prove", extra={"sid": sid}, method="POST", path="/mcp", timeout=5,
                    body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode(),
                    headers={"Content-Type": "application/json", "Mcp-Session-Id": sid, "Authorization": f"Bearer {credential}"})
        args.update(over)
        return attest.request(self.port, **args)

    def challenge(self, body):
        return self.post(body, path="/mcp/prove")

    def test_a_proven_session_sends_its_credential_on_the_proving_connection(self):
        self.start()
        sid, credential = self.session()
        status, raw = self.go(sid, credential)
        self.assertEqual((status, "tools" in json.loads(raw)["result"]), (200, True))

    def test_a_wrong_credential_or_unknown_session_never_sends_the_credential(self):
        self.start()
        sid, credential = self.session()
        for name, over in (("wrong-credential", dict(token=attest.derive("not-the-credential"))), ("unknown-sid", dict(sender="nosuchsid")),
                           ("wrong-direction", dict(direction=attest.GUEST_CALL)), ("wrong-recipient", dict(recipient="alpha"))):
            with self.subTest(case=name), self.assertRaises(attest.ProofRefused):
                self.go(sid, credential, **over)

    def test_every_refusal_for_a_session_that_gives_no_proof_is_the_same_403(self):
        self.start()
        sid, _ = self.session()
        nonce = attest.new_nonce()
        answers = {self.challenge({"nonce": nonce, "sid": other})[::2] for other in ("nosuchsid", "x" * 65, "has space", "")}
        self.assertEqual(len(answers), 1)
        status, body = answers.pop()
        self.assertEqual((status, json.loads(body)), (403, {"error": switchboard_canon.PROVE_REFUSED}))
        self.assertEqual(self.challenge({"nonce": nonce, "sid": 5})[0], 403)

    def test_an_unhandled_or_missing_key_is_refused_by_name(self):
        self.start()
        sid, _ = self.session()
        nonce = attest.new_nonce()
        for body, text in (({"nonce": nonce, "sid": sid, "x": 1}, "does not handle ['x']"), ({"nonce": nonce}, "missing ['sid']"),
                           ({"nonce": "zz", "sid": sid}, "32 lowercase hex")):
            with self.subTest(body=body):
                status, _, raw = self.challenge(body)
                self.assertEqual(status, 400)
                self.assertIn(text, json.loads(raw)["error"])
        self.assertEqual(self.challenge(b"{not json")[0], 400)

    def test_a_proof_stamps_nothing_and_writes_nothing(self):
        self.start()
        sid, credential = self.session()
        before = (self.state_path.read_bytes(), self.verifier_path.read_bytes())
        self.assertEqual(self.challenge({"nonce": attest.new_nonce(), "sid": sid})[0], 200)
        self.assertEqual((self.state_path.read_bytes(), self.verifier_path.read_bytes()), before)

    def test_the_proof_names_the_switchboards_own_port_and_carries_no_credential(self):
        self.start()
        sid, credential = self.session()
        nonce = attest.new_nonce()
        status, _, raw = self.challenge({"nonce": nonce, "sid": sid})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), {"proof": attest.mac(attest.derive(credential), attest.CANON_SESSION, sid, "switchboard", self.port, nonce)})
        self.assertNotIn(credential.encode(), raw)

    def test_the_flag_off_means_no_prove_route(self):
        self.start(canon=False)
        self.assertEqual(self.challenge({"nonce": attest.new_nonce(), "sid": "abc"})[0], 404)


class ProveInit(Server):
    """G81 Track D S2: POST /mcp/prove-init, the first-contact proof (attest.CANON_INIT) keyed by the canon trust key."""

    def key(self):
        return attest.derive((self.trust_dir / canon_trust.FILE).read_text())

    def test_the_proof_is_the_trust_keys_for_the_forwarder_and_the_switchboards_own_port(self):
        self.start()
        nonce = attest.new_nonce()
        status, _, raw = self.post({"nonce": nonce}, path="/mcp/prove-init")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), {"proof": attest.mac(self.key(), attest.CANON_INIT, "forwarder", "switchboard", self.port, nonce)})
        self.assertNotIn((self.trust_dir / canon_trust.FILE).read_text().encode(), raw)

    def test_an_unhandled_key_or_a_bad_nonce_is_refused_by_name(self):
        self.start()
        for body, text in (({"nonce": attest.new_nonce(), "sid": "x"}, "does not handle ['sid']"), ({}, "missing ['nonce']"),
                           ({"nonce": "zz"}, "32 lowercase hex")):
            with self.subTest(body=body):
                status, _, raw = self.post(body, path="/mcp/prove-init")
                self.assertEqual(status, 400)
                self.assertIn(text, json.loads(raw)["error"])

    def test_a_bad_key_file_is_a_503_naming_the_class_the_routes_stay_up_and_the_file_is_never_replaced(self):
        self.trust(ensure=False)
        self.trust_dir.mkdir(parents=True)
        (self.trust_dir / canon_trust.FILE).write_text("not a key")
        self.start(trust=False)                                   # startup with a malformed file must not abort registration
        status, _, raw = self.post({"nonce": attest.new_nonce()}, path="/mcp/prove-init")
        self.assertEqual((status, "malformed" in json.loads(raw)["error"]), (503, True))
        self.assertEqual(self.rpc("tools/list")[0], 200)
        self.assertEqual((self.trust_dir / canon_trust.FILE).read_text(), "not a key")

    def test_a_first_start_mints_the_key_and_a_later_one_keeps_it(self):
        self.trust(ensure=False)
        self.start(trust=False)
        first = (self.trust_dir / canon_trust.FILE).read_text()
        self.assertRegex(first, r"[0-9a-f]{64}")
        self.start(trust=False)
        self.assertEqual((self.trust_dir / canon_trust.FILE).read_text(), first)

    def test_the_flag_off_means_no_prove_init_route(self):
        self.start(canon=False)
        self.assertEqual(self.post({"nonce": attest.new_nonce()}, path="/mcp/prove-init")[0], 404)


class Registration(unittest.TestCase):
    def test_loopback_is_for_post_mcp_alone(self):
        router = switchboard.Router()
        router.register("POST", "/mcp", lambda request, caller: (200, {}, b""), auth="loopback")
        for method, path in (("GET", "/mcp"), ("POST", "/api/rooms"), ("GET", "/api/health"), ("POST", "/mcp/x")):
            with self.subTest(method=method, path=path), self.assertRaises(ValueError):
                switchboard.Router().register(method, path, lambda request, caller: (200, {}, b""), auth="loopback")

    def test_none_still_admits_only_the_two_diagnostics(self):
        with self.assertRaises(ValueError):
            switchboard.Router().register("POST", "/mcp", lambda request, caller: (200, {}, b""), auth="none")


if __name__ == "__main__":
    unittest.main()
