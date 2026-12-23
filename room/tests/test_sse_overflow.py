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

from room import store as store_module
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


class ByteBudget(unittest.TestCase):
    """P55-16 O5: a subscriber also holds at most SSE_BYTES of UTF-8 JSON payload, weighed once at admission. A frame that does not
    fit is the same overflow as the count cap: the store detaches the subscriber, never drains its queue, and the client resyncs."""
    MIB = 1 << 20

    def test_bytes_overflow_below_the_count_limit_detaches_the_subscriber_and_keeps_a_contiguous_prefix(self):
        store = Store()
        q = store.subscribe()
        for n in range(20):                                  # 1 MiB each: far under 5000 items, over 8 MiB together
            store.publish("append", {"seq": n, "pad": "x" * self.MIB})
        self.assertTrue(q.dropped)
        self.assertNotIn(q, store._subs)
        self.assertLessEqual(q.queued_bytes, store_module.SSE_BYTES)
        got = []
        while True:
            item = q.get_nowait()
            if item is None:                                 # the wake, after the admitted frames
                break
            got.append(item[1]["seq"])
        self.assertEqual((got, 0 < len(got) < 20), (list(range(len(got))), True))
        self.assertEqual(q.queued_bytes, 0)

    def test_a_byte_drop_on_the_wire_ends_the_stream_and_the_reconnect_walk_closes_the_gap(self):
        # Only the byte budget can trip here: 100 events is far under SSE_MAX, but ~20 MB of payload is over SSE_BYTES.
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
        q = store._subs[0]
        total = 100
        self.assertLess(total, store_module.SSE_MAX)
        for n in range(1, total + 1):                        # the client reads nothing while these publish
            store.upsert_event({"id": f"room:{n}", "arc": "A", "from": "oc", "to": ["jake"], "kind": "say", "body": "x" * 200_000})
        self.assertTrue(q.dropped)                           # dropped with the count cap out of reach: the bytes did it
        self.assertLessEqual(q.queued_bytes, store_module.SSE_BYTES)
        s.settimeout(30)
        buf = b""
        while True:                                          # returns only if the server ended the stream
            chunk = s.recv(1 << 20)
            if not chunk:
                break
            buf += chunk
        got = [int(l.split(b":")[-1]) for l in buf.split(b"\n") if l.startswith(b"id: ")]
        self.assertEqual((got == list(range(1, len(got) + 1)), len(got) < total), (True, True))
        last = got[-1] if got else 0
        walked, since = [], last
        while since < store.seq:                             # the reconnect's backfill through the real route
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            c.request("GET", f"/api/stream?since={since}&limit=500", headers={"X-Room-Token": "t"})
            page = json.loads(c.getresponse().read())
            c.close()
            walked += [e["seq"] for e in page["events"]]
            since = page["cursor"]
        self.assertEqual(got + walked, list(range(1, total + 1)))

    def test_the_weight_is_released_on_get_so_a_reader_that_keeps_up_is_never_dropped(self):
        store = Store()
        q = store.subscribe()
        for n in range(40):
            store.publish("append", {"seq": n, "pad": "x" * self.MIB})
            self.assertEqual(q.get_nowait()[1]["seq"], n)
        self.assertEqual((q.dropped, q.queued_bytes, q.qsize()), (False, 0, 0))

    def test_the_weight_is_utf8_bytes_not_characters(self):
        data = {"t": "é" * 1000}
        self.assertEqual(store_module._weight(("a", data)), len(json.dumps(data, ensure_ascii=False).encode("utf-8")))
        self.assertEqual(store_module._weight(None), 0)
        store = Store()
        q = store.subscribe()
        for _ in range(2):                                   # 3 Mi characters, 6 MiB of UTF-8, each: 6 MiB of characters would fit
            store.publish("append", {"t": "é" * (3 * self.MIB)})
        self.assertTrue(q.dropped)

    def test_one_frame_over_the_budget_takes_the_drop_path_and_leaves_a_wake(self):
        store = Store()
        q = store.subscribe()
        store.publish("append", {"pad": "x" * (store_module.SSE_BYTES + 1)})
        self.assertTrue(q.dropped)
        self.assertEqual((q.get_nowait(), q.queued_bytes), (None, 0))

    def test_a_direct_put_nowait_is_weighed_too_and_a_wake_always_fits(self):
        q = Store().subscribe()
        q.put_nowait(("append", {"seq": 1}))
        with self.assertRaises(queue.Full):
            q.put_nowait(("append", {"pad": "x" * (store_module.SSE_BYTES + 1)}))
        self.assertEqual((q.qsize(), q.get_nowait(), q.queued_bytes), (1, ("append", {"seq": 1}), 0))
        q.put_nowait(("append", {"pad": "x" * (store_module.SSE_BYTES - 100)}))
        q.put_nowait(None)                                   # zero weight: it fits beside a nearly full budget
        self.assertEqual(q.qsize(), 2)

    def test_concurrent_publishers_and_a_reader_leave_the_weight_at_zero(self):
        store = Store()
        q = store.subscribe()
        seen = []

        def read():
            while len(seen) < 800:
                try:
                    seen.append(q.get(timeout=5))
                except queue.Empty:
                    return
        reader = threading.Thread(target=read)
        reader.start()
        writers = [threading.Thread(target=lambda k=k: [store.publish("append", {"k": k, "n": n, "pad": "y" * 500}) for n in range(200)])
                   for k in range(4)]
        for t in writers:
            t.start()
        for t in writers + [reader]:
            t.join(timeout=30)
        self.assertEqual((q.dropped, len(seen), q.queued_bytes, q.qsize()), (False, 800, 0, 0))


if __name__ == "__main__":
    unittest.main()
