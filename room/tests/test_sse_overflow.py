"""Audit A4: a subscriber that overflows is detached and its stream ended, so the client's reconnect resyncs; before, the
event was dropped silently and the live connection stayed registered.

    python -m unittest room.tests.test_sse_overflow
"""
import http.client
import json
import queue
import socket
import threading
import time
import unittest

from room.server import make_server
from room.store import Store


class Overflow(unittest.TestCase):
    def test_overflow_detaches_the_subscriber_and_ends_its_stream(self):
        store = Store()
        q = store.subscribe()
        for n in range(5001):                       # nobody drains q: the stalled client
            store.publish("append", {"seq": n})
        self.assertNotIn(q, store._subs)
        self.assertTrue(q.dropped)
        self.assertEqual(q.get_nowait(), ("append", {"seq": 0}))    # nothing is popped from the middle of its queue

    def test_a_handler_reading_while_the_drop_runs_sees_a_contiguous_prefix_then_the_end(self):
        # P18-3: _drop used to drain the queue while the stream's handler was still getting from it, so the handler
        # wrote items from the middle (wire ids 1,2,3,4000,4001) and a resume from the last id skipped the rest.
        # The interleaving is forced, not left to the scheduler: after every pop the drop makes, the handler takes one.
        store = Store()
        q = store.subscribe()
        pop = queue.Queue.get_nowait
        got, ended = [], []

        def handler_step():                             # server._events: get, then the check, then the write
            try:
                item = pop(q)
            except queue.Empty:
                ended.append("empty")
                return
            if item is None or getattr(q, "dropped", False):
                ended.append("closed")
                return
            got.append(item[1]["seq"])

        for n in range(1, 5001):
            store.publish("append", {"seq": n})
        for _ in range(3):
            handler_step()
        for n in range(5001, 5004):                     # the three it took are replaced: the queue is full again
            store.publish("append", {"seq": n})

        def drop_pop():                                 # the drop's own pop, with the handler reading in between
            item = pop(q)
            handler_step()
            return item

        q.get_nowait = drop_pop
        store.publish("append", {"seq": 5004})          # overflows the queue
        while not ended:
            handler_step()
        self.assertEqual(got, list(range(1, len(got) + 1)))
        self.assertTrue(q.dropped)

    def test_the_live_stream_closes_on_the_sentinel_and_the_reconnect_gets_hello(self):
        store = Store()
        srv = make_server(store, "t", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]

        def open_stream(last=None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            self.addCleanup(c.close)
            c.putrequest("GET", "/events")
            c.putheader("X-Room-Token", "t")
            if last:
                c.putheader("Last-Event-ID", last)
            c.endheaders()
            return c.getresponse()

        r = open_stream()
        self.assertEqual(r.fp.readline().decode().strip(), "event: hello")
        deadline = time.time() + 5
        while not store._subs and time.time() < deadline:
            time.sleep(0.01)
        store._drop(store._subs[0])                 # what publish does when the queue is full
        rest = r.fp.read()                          # returns only if the server closed the stream
        self.assertNotIn(b"event: append", rest)
        self.assertEqual(store._subs, [])
        r2 = open_stream(f"{store.boot_id}:0")
        self.assertEqual(r2.fp.readline().decode().strip(), "event: hello")

    def test_a_stalled_client_then_its_reconnect_see_every_event_exactly_once(self):
        # P18-3 end to end (wire ids 1,2,3,4000,4001 before the fix): the stalled stream's ids plus the walk from the last
        # one it delivered are exactly 1..N, with no gap in the middle.
        store = Store()
        srv = make_server(store, "t", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        s = socket.socket()
        self.addCleanup(s.close)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        s.connect(("127.0.0.1", port))
        s.sendall(f"GET /events HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nX-Room-Token: t\r\n\r\n".encode())
        deadline = time.time() + 5
        while not store._subs and time.time() < deadline:
            time.sleep(0.01)
        total = 9000
        for n in range(1, total + 1):                # the client reads nothing while these publish
            store.upsert_event({"id": f"room:{n}", "arc": "A", "from": "oc", "to": ["jake"], "kind": "say", "body": "x" * 2000})
        s.settimeout(10)
        buf = b""
        while True:                                  # returns only if the server ended the stream
            chunk = s.recv(1 << 20)
            if not chunk:
                break
            buf += chunk
        got = [int(l.split(b":")[-1]) for l in buf.split(b"\n") if l.startswith(b"id: ")]
        self.assertLess(len(got), total)
        self.assertEqual(got, list(range(1, len(got) + 1)))
        last = got[-1] if got else 0                 # an overflowed connection may close before any append arrives
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.addCleanup(c.close)
        c.putrequest("GET", "/events")               # the reconnect, through the real route
        c.putheader("X-Room-Token", "t")
        c.putheader("Last-Event-ID", f"{store.boot_id}:{last}")
        c.endheaders()
        r = c.getresponse()
        self.assertEqual(r.fp.readline().decode().strip(), "event: hello")
        hello = json.loads(r.fp.readline().decode()[len("data: "):])
        self.assertEqual(hello["cursor"], store.seq)
        walked, since = [], last
        while since < store.seq:                     # the backfill
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", f"/api/stream?since={since}&limit=500", headers={"X-Room-Token": "t"})
            page = json.loads(c.getresponse().read())
            c.close()
            walked += [e["seq"] for e in page["events"]]
            since = page["cursor"]
        self.assertEqual(got + walked, list(range(1, total + 1)))

    def test_a_gap_over_one_replay_page_sends_no_partial_replay(self):
        store = Store()
        for n in range(1, 5003):
            store.upsert_event({"id": f"room:{n}", "arc": "A", "from": "oc", "to": ["jake"], "kind": "say", "body": "x"})
        srv = make_server(store, "t", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        self.addCleanup(c.close)
        c.putrequest("GET", "/events")
        c.putheader("X-Room-Token", "t")
        c.putheader("Last-Event-ID", f"{store.boot_id}:0")
        c.endheaders()
        r = c.getresponse()
        self.assertEqual(r.fp.readline().decode().strip(), "event: hello")
        self.assertIn('"replayed_from": null', r.fp.readline().decode())
        r.fp.readline()                             # the blank line ending hello
        r.fp.raw._sock.settimeout(1)                       # nothing follows (the next frame is a 15 s heartbeat): no append
        with self.assertRaises(OSError):
            r.fp.readline()


if __name__ == "__main__":
    unittest.main()
