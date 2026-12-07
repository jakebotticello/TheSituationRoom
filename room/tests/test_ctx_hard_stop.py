"""oc#263: the hard stop closes a Codex chair at its lowered limit, and keeps it through a blip.

    python -m unittest room.tests.test_ctx_hard_stop
"""
import datetime

from room import roomconfig
from room.tests.test_ctx_limits import CEILINGS, WINDOW
from room.tests.test_occap import Rig

CX = '[chairs.cx1]\nvendor = "codex"\nroles = ["ENG"]\narc = "T_arc"\n'


class HardStop(Rig):
    def setUp(self):
        super().setUp()
        roomconfig.freeze(roomconfig.parse(CX))

    def codex(self, used):
        read = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.state["cx1"] = {"session": "s-cx1", "booted_s": 600, "used": used, "vendor": "codex", "window": WINDOW,
                             "read_at": read}

    def test_one_token_under_the_lowered_hard_stop_is_open_and_at_it_is_closed(self):
        a = self.approvals()
        for used, want in ((CEILINGS["hard"] - 1, None), (CEILINGS["hard"], "hard")):
            self.codex(used)
            self.assertEqual(a.past_hard("cx1"), want)

    def test_a_blip_keeps_the_limits_that_went_with_the_last_good_count(self):
        a = self.approvals()
        self.codex(CEILINGS["hard"])
        self.assertEqual(a.past_hard("cx1"), "hard")
        self.state["cx1"] = {"session": "s-cx1", "booted_s": 600, "used": None, "vendor": "codex"}
        self.assertEqual(a.past_hard("cx1"), "hard")
