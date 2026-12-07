"""Test support, not tests: a stand-in room for the chair hooks that PROVES itself the way the real room does (G81 Track D S3a).

A hook now asks POST /api/chair/prove first and sends its bearer only on the connection that proof came back on. Subclass `Proving`,
put what the room should say to the real call in `real(self, body)` (it sends the answer), and start it with `serve()`:

    class Ok(hook_room.Proving):
        def real(self, body):
            self.reply(200, b'{"nudge": null}')

    url = hook_room.serve(self, Ok)                       # -> "http://127.0.0.1:<port>"; stopped when the test ends
    env = hook_room.env(url, ...)                          # the chair's hook env, with ROOM_ID
"""
import http.server
import json
import threading

from room import attest

CHAIR, TOKEN, ROOM = "c1", "t", "tsar"


class Proving(http.server.BaseHTTPRequestHandler):
    """The room's side of a hook's call: a correct proof for CHAIR/TOKEN/ROOM on /api/chair/prove, `real` for anything else."""
    protocol_version = "HTTP/1.1"
    chair, token, room = CHAIR, TOKEN, ROOM
    proofs = None                                     # a test may set a list of proof tokens (several generations) or a bad proof

    def log_message(self, *a):
        pass

    def reply(self, status, data, **headers):
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        if self.path == "/api/chair/prove":
            nonce = attest.challenge(json.loads(body), ("chair",))
            tokens = self.proofs if self.proofs is not None else [self.token]
            return self.reply(200, json.dumps(attest.answer_many([attest.derive(t) for t in tokens], attest.CHAIR_CALL, self.chair,
                                                                 self.room, self.server.server_address[1], nonce)).encode())
        return self.real(json.loads(body or b"{}"))

    def real(self, body):
        self.reply(200, b"{}")


def serve(test, handler, bind=http.server.ThreadingHTTPServer):
    """Start `handler` on an ephemeral loopback port; -> its origin. `.seen` on the server lists every (path, Authorization) it got."""
    srv = bind(("127.0.0.1", 0), handler)
    srv.seen = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    test.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
    test.last_server = srv
    return f"http://127.0.0.1:{srv.server_address[1]}"


def env(url, **extra):
    """The hook env a chair is given (ROOM_URL, ROOM_ID, ROOM_CHAIR, ROOM_CHAIR_TOKEN) for CHAIR/TOKEN/ROOM, plus `extra`."""
    return {"ROOM_URL": url, "ROOM_ID": ROOM, "ROOM_CHAIR": CHAIR, "ROOM_CHAIR_TOKEN": TOKEN, **extra}
