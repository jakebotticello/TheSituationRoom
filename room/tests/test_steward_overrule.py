"""orch#262 / P36-20: the target-room side of the Steward's overrule (room/steward_overrule.py, Overrules.preview_for_steward and
steward_issued), on the same synthetic rig as test_approval_overrule. No real call is executed.

    python -m unittest room.tests.test_steward_overrule
"""
import functools
import json
import re
from unittest import mock

from room import config, mcp, overcap, steward_link, steward_overrule
from room.tests.test_approval_overrule import OverruleRig
from room.tests.test_slice3 import ARC
from room.writes import RoomError

RID = "0123456789abcdef0123456789abcdef"
RID2 = "fedcba9876543210fedcba9876543210"


class Rail(OverruleRig):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(config, "ROOM_ARC", ARC)
        patch.start()
        self.addCleanup(patch.stop)
        self.ov = self.a.overrules
        self.once = functools.partial(steward_link.once, self.room.log, self.store)
        self.record = functools.partial(steward_link.record_outcome, self.room.log, self.store)

    def flagged(self, n=1):
        target = self.deny(n)
        self.flag(target)
        return target

    def body(self, target, **extra):
        return {"approval": target, "call_sha256": self.ov.preview(target)["call_sha256"], "finding": "false deny", **extra}

    def issue_owner(self, target):
        return self.ov.issue({"approval": target, "call_sha256": self.ov.preview(target)["call_sha256"]}, principal="jake")

    def issue(self, target, rid=RID, body=None):
        return steward_overrule.issue(self.ov, self.once, self.record, rid, body or self.body(target))

    def refused(self, call, status, said):
        before = self.counts()
        with self.assertRaises(RoomError) as caught:
            call()
        self.assertEqual((caught.exception.status, said in caught.exception.detail), (status, True), caught.exception.detail)
        self.assertEqual(self.counts()[1], before[1])


class Preview(Rail):
    def test_it_shows_what_the_desk_card_shows_and_changes_nothing(self):
        target = self.flagged()
        before = (self.counts(), json.dumps(self.lists(), sort_keys=True))
        out = steward_overrule.preview(self.ov, ARC, {"approval": target})
        self.assertEqual(out, self.ov.preview(target))
        self.assertEqual((out["state"], out["mode"], out["available"]), ("denied", "retry", True))
        self.assertEqual((self.counts(), json.dumps(self.lists(), sort_keys=True)), before)       # The owner's list is untouched, byte for byte

    def test_the_call_it_shows_has_key_shaped_text_hidden(self):
        self.payload["tool_input"] = {"questions": ["x"], "api_key": "sk-live-1234567890"}
        self.decide()
        target = self.target()
        self.flag(target)
        shown = json.dumps(steward_overrule.preview(self.ov, ARC, {"approval": target}))
        self.assertNotIn("sk-live-1234567890", shown)

    def test_an_unflagged_dismissed_overruled_or_other_arc_deny_is_refused_by_name(self):
        plain = self.deny(1)
        self.refused(lambda: steward_overrule.preview(self.ov, ARC, {"approval": plain}), 409, "not an open deny")
        flagged = self.flagged(2)
        sha = self.ov.preview(flagged)["call_sha256"]
        self.refused(lambda: steward_overrule.preview(self.ov, "OTHER_ARC", {"approval": flagged}), 409, "another arc")
        self.ov.dismiss({"approval": flagged, "call_sha256": sha}, principal="jake")
        self.refused(lambda: steward_overrule.preview(self.ov, ARC, {"approval": flagged}), 409, "not an open deny")
        third = self.flagged(3)
        self.issue(third)
        self.refused(lambda: steward_overrule.preview(self.ov, ARC, {"approval": third}), 409, "not an open deny")

    def test_an_actual_over_cap_deny_previews_by_the_id_its_notice_names_and_only_once_flagged(self):
        """P23-13 (denies 1072040 and 1073321): the call is recorded whole at the deny, but the Steward's preview shows it only for a flagged,
        open deny, by the exact recorded id. An unflagged one and an unknown id (a bare number) are each refused by name."""
        self.payload.update(tool_name="Bash", tool_input={"command": "curl -X POST http://example.com/" + "z" * mcp.BODY_CAP})
        self.a._target = lambda chair, verdict: "oc"
        with mock.patch.object(overcap, "save", side_effect=OSError("disk full")):   # P54-17: only an unsavable call is denied
            out = self.decide()
        self.assertEqual(out["decision"], "deny", out)
        (target,) = re.findall(r"\(approval (room:\d+)\)", out["reason"])         # the id the deny names to the chair
        self.refused(lambda: steward_overrule.preview(self.ov, ARC, {"approval": target}), 409, "not an open deny")
        self.refused(lambda: steward_overrule.preview(self.ov, ARC, {"approval": target.split(":")[1]}), 409, "no complete recorded call")
        self.flag(target)
        shown = steward_overrule.preview(self.ov, ARC, {"approval": target})
        self.assertEqual((shown["state"], shown["available"], shown["call_sha256"]), ("denied", True, self.ov.call_sha(target)))
        self.assertTrue(shown["call"]["tool_input"]["command"].startswith("curl -X POST http://example.com/"))

    def test_a_held_call_is_not_shown(self):
        self.payload.update(tool_name="Write", tool_input={"file_path": self.outside, "content": "pending"})
        self.a._target = lambda chair, verdict: "oc"
        seen = []

        def click():
            with self.assertRaisesRegex(ValueError, "not an open deny"):
                self.ov.preview_for_steward(ARC, self.target(pending=True))
            seen.append(1)
            self.issue_owner(self.target(pending=True))
        self.ft.actions = [click]
        self.decide()
        self.assertEqual(seen, [1])

    def test_keys_are_refused_by_name(self):
        target = self.flagged()
        for body in ({}, {"approval": target, "call_sha256": "x"}, {"approval": 7}, {"approval": ""}, [target]):
            with self.subTest(body=body):
                self.refused(lambda b=body: steward_overrule.preview(self.ov, ARC, b), 400, "")


class Issue(Rail):
    def test_a_flagged_deny_is_issued_once_with_the_full_echo(self):
        target = self.flagged()
        out = self.issue(target)
        body = self.body(target)
        self.assertEqual({k: out[k] for k in ("receipt", "outcome", "approval", "call_sha256", "mode", "state", "by")},
                         {"receipt": {"id": RID}, "outcome": "issued", "approval": target, "call_sha256": body["call_sha256"],
                          "mode": "retry", "state": "issued", "by": "steward"})
        self.assertEqual((out["chair"], self.store.events[out["id"]]["meta"]["by"], self.counts()[1]), ("c1", "steward", 1))

    def test_a_repeat_of_the_receipt_returns_the_first_answer_and_issues_nothing(self):
        target = self.flagged()
        first = self.issue(target)
        with mock.patch.object(self.ov, "issue", side_effect=AssertionError("issued again")):
            again = self.issue(target)
        self.assertEqual(({k: v for k, v in again.items() if k != "repeat"}, again["repeat"]), (first, True))
        self.assertEqual(self.counts()[1], 1)

    def test_a_refusal_is_recorded_and_raised_again_on_the_same_receipt(self):
        target = self.deny(1)                                                    # not flagged
        self.refused(lambda: self.issue(target), 409, "not flagged")
        self.flag(target)                                                        # now it would pass, but the receipt is spent
        self.refused(lambda: self.issue(target), 409, "recorded")
        self.assertEqual(self.issue(target, rid=RID2)["state"], "issued")        # a new receipt asks afresh

    def test_one_receipt_for_another_action_is_refused(self):
        target = self.flagged()
        self.issue(target)
        other = self.flagged(2)
        self.refused(lambda: self.issue(other, rid=RID), 409, "another action")
        self.assertEqual(self.counts()[1], 1)

    def test_extra_or_missing_keys_and_a_bad_hash_refuse_by_name_before_any_receipt(self):
        target = self.flagged()
        good = self.body(target)
        for body, status in (({**good, "body": "chimichanga"}, 400), ({k: v for k, v in good.items() if k != "finding"}, 400),
                             ({**good, "call_sha256": "nope"}, 400)):
            with self.subTest(body=sorted(body)):
                self.refused(lambda b=body: steward_overrule.issue(self.ov, self.once, self.record, RID, b), status, "")
        self.refused(lambda: steward_overrule.issue(self.ov, self.once, self.record, "short", good), 400, "32 lowercase hex")
        self.assertEqual(self.once(RID, "overrule", "0" * 64)[0], steward_link.NEW)        # nothing was recorded for RID

    def test_an_intent_with_no_outcome_reconciles_by_reading_the_row_and_never_issues_again(self):
        target = self.flagged()
        body = self.body(target)
        sha = steward_link.action_sha("overrule", target, {"call_sha256": body["call_sha256"], "finding": body["finding"]})
        self.assertEqual(self.once(RID, "overrule", sha)[0], steward_link.NEW)      # the intent, then the process died
        self.refused(lambda: self.issue(target, body=body), 409, "no Steward overrule exists")
        self.assertEqual(self.counts()[1], 0)                                          # not issued on an unknown result
        self.ov.issue(body, principal="steward")                                       # the issue had in fact landed
        with mock.patch.object(self.ov, "issue", side_effect=AssertionError("issued again")):
            out = self.issue(target, body=body)
            self.assertEqual((out["outcome"], out["state"], out["repeat"]), ("issued", "issued", True))
            self.assertEqual(self.issue(target, body=body)["id"], out["id"])        # the outcome is now recorded: a plain repeat
        self.assertEqual(self.counts()[1], 1)

    def test_an_unexpected_error_leaves_the_receipt_pending_for_reconciliation(self):
        target = self.flagged()
        with mock.patch.object(self.ov, "issue", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            self.issue(target)
        self.refused(lambda: self.issue(target), 409, "pending")

    def test_an_owner_issued_overrule_is_not_reconciled_as_the_stewards(self):
        target = self.flagged()
        self.issue_owner(target)
        self.refused(lambda: self.issue(target), 409, "issued by the owner")

    def test_the_transaction_still_refuses_what_lands_after_the_preview(self):
        target = self.flagged()
        body = self.body(target)
        self.ov.dismiss({"approval": target, "call_sha256": body["call_sha256"]}, principal="jake")
        self.refused(lambda: self.issue(target, body=body), 409, "dismissed")

    def test_the_owners_path_is_unchanged(self):
        target = self.flagged()
        before = json.dumps(self.lists(), sort_keys=True)
        steward_overrule.preview(self.ov, ARC, {"approval": target})
        self.assertEqual(json.dumps(self.lists(), sort_keys=True), before)
        self.assertEqual(self.issue_owner(target)["state"], "issued")
        self.assertNotIn("steward", json.dumps(self.events("approval_overrule")))
