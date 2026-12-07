"""`say to=desktop` (room/desktop.py): who may send, the frame heartbeat, the feed, and the NOT PICKED UP report."""
import json
import threading
import unittest
import urllib.error
import urllib.request

from room import db, desktop, roomconfig
from room.server import make_server
from room.tests.test_mcp import Base


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Desktop(Base):
    def setUp(self):
        super().setUp()
        was = roomconfig.freeze(roomconfig.parse('[chairs.c1]\nvendor = "claude"\nroles = ["OC"]\n'
                                                 '[chairs.c2]\nvendor = "claude"\n'))
        self.addCleanup(roomconfig.freeze, was)
        self.clock = Clock()
        self.room.desktop = desktop.Desktop(self.store, self.log, "T_arc", now=self.clock)

    def say(self, chair="c1", to="desktop", body="deploy done"):
        return self.call("say", {"to": to, "body": body}, chair=chair)

    def warm(self):
        self.room.desktop.feed(0)

    def test_refused_while_the_frame_is_not_polling_and_nothing_is_logged(self):
        r = self.say()
        self.assertTrue(r["isError"])
        self.assertIn("frame is not polling", r["content"][0]["text"])
        self.assertEqual(self.log.since(0), [])

    def test_refused_once_the_heartbeat_is_older_than_the_window(self):
        self.warm()
        self.clock.t += desktop.HEARTBEAT_S + 1
        self.assertTrue(self.say()["isError"])

    def test_only_an_oc_holder_sends_and_only_alone(self):
        self.warm()
        self.assertIn("only an OC", self.say(chair="c2")["content"][0]["text"])
        self.assertIn("alone", self.call("say", {"to": ["desktop", "jake"], "body": "x"})["content"][0]["text"])
        self.assertEqual(self.log.since(0), [])

    def test_ask_to_desktop_is_refused(self):
        r = self.call("ask", {"to": "desktop", "items": ["D1: ok?"]})
        self.assertTrue(r["isError"])
        self.assertIn("use say to=desktop", r["content"][0]["text"])

    def test_a_send_is_logged_whole_and_served_once_the_frame_polls(self):
        self.warm()
        r = self.say(body="y" * 900)
        self.assertFalse(r["isError"])
        self.assertTrue(r["structuredContent"]["queued"])
        (ev,) = self.log.since(0)
        self.assertEqual(len(ev["body"]), 900)
        (row,) = self.room.desktop.feed(0)
        self.assertEqual((row["id"], row["from"], row["body"]), (ev["id"], "c1", "y" * 900))
        self.assertEqual(self.room.desktop.feed(row["seq"]), [])

    def test_an_expired_notice_is_not_served(self):
        self.warm()
        self.say()
        self.clock.t += desktop.KEEP_S + 1
        self.assertEqual(self.room.desktop.feed(0), [])

    def test_a_notice_nobody_fetched_is_reported_to_the_sender_once(self):
        self.warm()
        sent = self.say()["structuredContent"]["id"]
        self.assertEqual(self.room.desktop.pass_(), 0)
        self.clock.t += desktop.PICKUP_S + 1
        self.assertEqual(self.room.desktop.pass_(), 1)
        self.assertEqual(self.room.desktop.pass_(), 0)
        said = self.log.since(0)[-1]
        self.assertEqual((said["from"], said["to"], said["refs"]), ("room", ["c1"], [sent]))
        self.assertTrue(said["body"].startswith(f"NOT PICKED UP by desktop ({sent})"))

    def test_a_fetched_notice_is_never_reported(self):
        self.warm()
        self.say()
        self.room.desktop.feed(0)
        self.clock.t += desktop.PICKUP_S + 1
        self.assertEqual(self.room.desktop.pass_(), 0)
        self.assertEqual(len(self.log.since(0)), 1)


class Route(Base):
    def setUp(self):
        super().setUp()
        self.room.desktop = desktop.Desktop(self.store, self.log, "T_arc")
        self.server = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def get(self, query=""):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{self.url}/api/notices{query}", headers={"X-Room-Token": "browser-token"}), timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_a_poll_is_the_heartbeat_and_returns_notices(self):
        self.assertFalse(self.room.desktop.ready())
        self.assertEqual(self.get(), (200, {"notices": []}))
        self.assertTrue(self.room.desktop.ready())

    def test_an_unknown_key_is_refused_by_name_and_is_not_a_heartbeat(self):
        status, body = self.get("?since=3")
        self.assertEqual(status, 400)
        self.assertIn("since", json.dumps(body))
        self.assertFalse(self.room.desktop.ready())


if __name__ == "__main__":
    unittest.main()
