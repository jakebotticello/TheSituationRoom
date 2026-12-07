"""oc#263: the display and the lifecycle watch use a Codex seat's lowered limits; cap_input carries the window.

    python -m unittest room.tests.test_ctx_watch
"""
import types

from room import context, roomconfig
from room.approve import cap_input
from room.tests.test_ctx_limits import CEILINGS, WINDOW
from room.tests.test_lifecycle import NOW, Rig

CX = roomconfig.parse('[chairs.cc5]\nvendor = "codex"\nroles = ["ENG"]\n')


class Watch(Rig):
    def codex(self, used):
        r = self.row("cc5", "ENG", "s-cc5", 0, window=WINDOW)
        r.update(vendor="codex", origin="room")
        r["context"].update(used=used, pct=round(100 * used / WINDOW, 1))
        return r

    def test_the_display_shows_the_lowered_seam_and_handoff(self):
        live = types.SimpleNamespace(thread_id="s-cc5", rollout=None, usage={"last": {"totalTokens": 1}, "modelContextWindow": WINDOW})
        ctx = context.annotate([self.codex(1)], {"cc5": live}, NOW.timestamp())[0]["context"]
        self.assertEqual((ctx["seam"], ctx["limit"], ctx["limit_source"]), (CEILINGS["seam"], CEILINGS["handoff"], "window"))

    def test_the_watch_orders_at_the_lowered_handoff_point_not_the_configured_one(self):
        w = self.new_watch(cfg=CX)
        w.pass_([self.codex(CEILINGS["handoff"] - 1)])
        self.assertEqual({t for _, _, t in self.said()}, {"cc_seam@?"})    # a Codex count is unknown: "@?"
        w.pass_([self.codex(CEILINGS["handoff"])])
        self.assertIn("cc_tcp@?", {t for _, _, t in self.said()})

    def test_cap_input_carries_vendor_window_and_read_at(self):
        ref = type("R", (), {"booting": None, "session_id": "s", "booted_at": 0, "since": 0})()
        got = cap_input(ref, {"used": 5, "window": WINDOW, "read_at": "t"}, 0, 100, "cwd", "codex")
        self.assertEqual((got["vendor"], got["window"], got["read_at"]), ("codex", WINDOW, "t"))
