"""cc11#7: the server's refusal and stream edges. A refused POST must not leave its unread body to be parsed as the next
request, and HEAD on the endless /events stream answers with headers only.

    python -m unittest room.tests.test_server_edges
"""
import http.client
import json
import socket
import threading
import unittest

from room import server
from room.store import Store


class Edges(unittest.TestCase):
    def setUp(self):
        self.srv = server.make_server(Store(), "tok", port=0)
        self.srv.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.port = self.srv.server_address[1]

    def test_a_refused_post_closes_the_socket_so_its_unread_body_is_not_the_next_request(self):
        body = json.dumps({"name": "x"}).encode()
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall((f"POST /api/layout/save HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nContent-Type: application/json\r\n"
                       f"Content-Length: {len(body)}\r\n\r\n").encode())      # no X-Room-Token: refused before the body is read
            s.sendall(body)
            data = b""
            while chunk := s.recv(4096):
                data += chunk                                               # EOF means the server closed its side
        self.assertEqual(data.count(b"HTTP/1.1 "), 1, data)
        self.assertTrue(data.startswith(b"HTTP/1.1 403"), data)

    def test_a_non_ascii_token_is_a_403_not_a_500(self):
        # hmac.compare_digest raises TypeError on a non-ASCII str, and a header arrives latin-1 decoded
        body = json.dumps({"name": "x"})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("POST", "/api/layout/save", body, {"X-Room-Token": "ték", "Content-Type": "application/json"})
        self.assertEqual(conn.getresponse().status, 403)

    def test_head_on_the_event_stream_returns_its_headers_and_no_body(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("HEAD", "/events", headers={"X-Room-Token": "tok"})
        r = conn.getresponse()
        self.assertEqual((r.status, r.getheader("Content-Type")), (200, "text/event-stream; charset=utf-8"))
        self.assertEqual(r.read(), b"")
        # http.client reads no body for a HEAD, so the headers alone cannot tell: the old route fell into the SSE loop, which
        # subscribes before it answers and holds the subscription until its next heartbeat fails.
        self.assertEqual(self.srv.store._subs, [])


if __name__ == "__main__":
    unittest.main()
