"""P54-35: the Desk's path-scoped commit is refused while the Reviews card still counts its bytes due (approve.py over
reviews.unreviewed). The requests and results go through the real `review` tool; nothing is committed.

    python -m unittest room.tests.test_review_land_guard
"""
import contextlib
import hashlib
from unittest import mock

from room import config, reviews, rules
from room.approve import Approvals
from room.tests.test_gitdiff_wt import junction
from room.tests.test_slice3 import FakeTime, LadderRig

COMMIT = "git commit -m 'fixture' -- "


class LandGuard(LadderRig):
    def setUp(self):
        super().setUp()
        ft = FakeTime()
        policy = rules.Rules(config.RULES, roles_of=lambda c: ("DESK",), permissions_of=lambda c: ("git_push",))
        self.approvals = Approvals(self.room, policy, workspace_of=lambda c: str(self.ws), clock=ft.clock, sleep=ft.sleep,
                                   poll_s=1)
        (self.ws / "room").mkdir()
        self.file = self.ws / "room" / "a.py"
        self.sha = self.put(self.file, b"one\n")
        self.seq = 0

    def put(self, path, data):
        path.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def review(self, **a):
        return self.room.call("c1", "review", a)

    def request(self, path="C:/elsewhere/wt/room/a.py", rid="r1"):
        self.review(op="request", review_id=rid, reviewer="c1", paths=[{"path": path, "sha": self.sha}])

    def commit(self, operand="room/a.py", **kw):
        self.seq += 1
        return self.approvals.decide("c1", {"tool_name": "Bash", "tool_input": {"command": COMMIT + operand},
                                            "tool_use_id": f"t{self.seq}", "cwd": str(self.ws)}, **kw)

    def assert_refused(self, got, *words):
        self.assertEqual((got["decision"], got["rule"]), ("deny", "review due"), got["reason"])
        for word in words:
            self.assertIn(word, got["reason"])

    def test_due_bytes_are_refused_by_name_until_the_result_is_posted(self):
        self.assertEqual(self.commit()["decision"], "allow", "control: nothing is due")
        self.request()                                                  # the request spells another tree's path
        self.assert_refused(self.commit(), "C:/elsewhere/wt/room/a.py", "review r1", "c1")
        self.review(op="result", review_id="r1", status="pass", paths=[{"path": "C:/elsewhere/wt/room/a.py", "sha": self.sha}])
        self.assertEqual(self.commit()["decision"], "allow")

    def test_only_the_same_bytes_under_the_same_name_are_refused(self):
        self.request()
        self.put(self.ws / "room" / "b.py", b"one\n")
        self.assertEqual(self.commit("room/b.py")["decision"], "allow", "another file's identical bytes")
        self.put(self.file, b"two\n")
        self.assertEqual(self.commit()["decision"], "allow", "new bytes")
        self.file.unlink()
        self.assertEqual(self.commit()["decision"], "allow", "a deletion takes no bytes")

    def test_a_directory_operand_is_walked(self):
        self.request()
        self.assert_refused(self.commit("room"), "review r1")

    def test_a_link_is_refused_and_never_read_through(self):
        outside = self.ws.parent / "outside"
        outside.mkdir()
        self.put(outside / "a.py", b"one\n")
        junction(self.ws / "linked", outside)                  # the operand's own folder
        junction(self.ws / "room" / "sub", outside)            # met while walking a directory operand
        self.request()
        self.file.unlink()
        with mock.patch.object(reviews, "file_sha256", wraps=reviews.file_sha256) as read:
            for operand in ("linked", "linked/a.py", "room"):
                with self.subTest(operand=operand):
                    self.assert_refused(self.commit(operand), "link or junction")
        read.assert_not_called()

    def test_a_linked_file_under_a_due_name_is_refused(self):
        self.request()
        target = self.ws.parent / "target.py"
        self.put(target, b"one\n")
        self.file.unlink()
        stand_in = contextlib.nullcontext()
        try:
            self.file.symlink_to(target)
        except OSError:                          # no symlink privilege: the same answer from islink, on a plain file
            self.put(self.file, b"one\n")
            stand_in = mock.patch.object(reviews.os.path, "islink", lambda p: str(p).endswith("a.py"))
        with stand_in, mock.patch.object(reviews, "file_sha256", wraps=reviews.file_sha256) as read:
            for operand in ("room/a.py", "room"):
                with self.subTest(operand=operand):
                    self.assert_refused(self.commit(operand), "link or junction")
        read.assert_not_called()

    def test_every_codex_action_check_is_looked_at(self):
        self.request()
        checks = [{"tool_name": "Bash", "tool_input": {"command": "git status"}},
                  {"tool_name": "Bash", "tool_input": {"command": COMMIT + "room/a.py"}}]
        self.assert_refused(self.commit(action_context={"checks": checks}), "review r1")

    def test_a_card_or_a_file_that_cannot_be_read_refuses(self):
        self.request()
        with mock.patch.object(reviews, "file_sha256", return_value=None):
            self.assert_refused(self.commit(), "cannot read")
        with mock.patch.object(reviews, "project", side_effect=ZeroDivisionError("boom")):
            self.assert_refused(self.commit(), "cannot check", "boom")
