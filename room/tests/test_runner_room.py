"""room/runner.py alone (P49-15): submit writes create-only, check holds the output allowlist, read refuses what doesn't fit it.
The elevated side is not part of the release, so nothing here imports it; the cases that drive it or pin the room's vocabularies
equal to it stay in test_runner.py, which the release leaves out (.gitattributes export-ignore)."""
import json
import pathlib
import tempfile
import unittest

from room import runner


def _ok(verb, **fields):
    return {"nonce": "a" * 32, "verb": verb, "ok": True, "ts": 1, "error_code": "none", "error_class": "none",
            "winerror": 0, **fields}


class Submit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        (self.root / "inbox").mkdir()
        (self.root / "outbox").mkdir()

    def test_submit_writes_the_fixed_body_and_is_create_only(self):
        nonce = runner.submit("service_query", root=self.root, token=lambda n: "b" * 32)
        self.assertEqual(nonce, "b" * 32)
        body = json.loads((self.root / "inbox" / (nonce + ".json")).read_text())
        self.assertEqual(body, {"v": 1, "verb": "service_query", "nonce": nonce})
        with self.assertRaises(FileExistsError):
            (self.root / "inbox" / (nonce + ".json")).open("x")

    def test_submit_carries_args_only_for_a_verb_that_takes_them(self):
        nonce = runner.submit("broker_services", {"op": "stop"}, root=self.root, token=lambda n: "c" * 32)
        body = json.loads((self.root / "inbox" / (nonce + ".json")).read_text())
        self.assertEqual(body["args"], {"op": "stop"})

    def test_unknown_verb_and_bad_args_are_refused_before_any_write(self):
        with self.assertRaises(runner.RunnerError):
            runner.submit("delete_everything", root=self.root)
        with self.assertRaises(runner.RunnerError):
            runner.submit("broker_services", {"op": "reboot"}, root=self.root)
        self.assertEqual(list((self.root / "inbox").iterdir()), [])

    def test_no_inbox_is_a_named_refusal(self):
        """With no runner registered there is no inbox: the refusal names it, and says the runner is not installed."""
        with self.assertRaises(runner.RunnerError) as refused:
            runner.submit("service_query", root=self.root / "missing")
        self.assertIn("it is not installed", str(refused.exception))


class Check(unittest.TestCase):
    def test_base_only_result_passes(self):
        result = _ok("service_query", services=[])
        self.assertEqual(runner.check(result, "a" * 32), result)

    def test_wrong_nonce_is_refused(self):
        with self.assertRaises(runner.RunnerError):
            runner.check(_ok("service_query", services=[]), "b" * 32)

    def test_extra_key_is_refused(self):
        with self.assertRaises(runner.RunnerError):
            runner.check({**_ok("service_query", services=[]), "extra": 1}, "a" * 32)

    def test_unknown_verb_in_result_is_refused(self):
        with self.assertRaises(runner.RunnerError):
            runner.check(_ok("delete_everything"), "a" * 32)

    def test_error_value_outside_the_fixed_enum_is_refused(self):
        bad = {**_ok("service_query", services=[]), "error_code": "nope"}
        with self.assertRaises(runner.RunnerError):
            runner.check(bad, "a" * 32)

    def test_broker_services_shape(self):
        result = _ok("broker_services", op="stop", before={"TSaRPushBroker": 4, "TSaRPushClient": 1},
                    after={"TSaRPushBroker": 1, "TSaRPushClient": 1}, errors={}, push_outcome="n/a")
        self.assertEqual(runner.check(result, "a" * 32), result)

    def test_broker_services_wrong_service_name_in_errors_is_refused(self):
        result = _ok("broker_services", op="stop", before={"TSaRPushBroker": None, "TSaRPushClient": None},
                    after={"TSaRPushBroker": None, "TSaRPushClient": None}, errors={"NotAService": 5}, push_outcome="n/a")
        with self.assertRaises(runner.RunnerError):
            runner.check(result, "a" * 32)

    def test_broker_update_shape(self):
        result = _ok("broker_update", commit="a" * 40, dry_run="", applied=True, apply_report="",
                    before={"TSaRPushBroker": 1, "TSaRPushClient": 1}, after={"TSaRPushBroker": 4, "TSaRPushClient": 4},
                    errors={})
        self.assertEqual(runner.check(result, "a" * 32), result)

    def test_broker_services_failure_still_carries_its_fields(self):
        """ok:false and error_code verb_incomplete: the verb ran and reported, it just did not fully succeed."""
        result = {**_ok("broker_services"), "ok": False, "error_code": "verb_incomplete",
                 "op": "stop", "before": {"TSaRPushBroker": 4, "TSaRPushClient": 4},
                 "after": {"TSaRPushBroker": 4, "TSaRPushClient": 4}, "errors": {"TSaRPushClient": 1062},
                 "push_outcome": "push outcome unknown"}
        self.assertEqual(runner.check(result, "a" * 32), result)

    def test_broker_update_failure_still_carries_its_fields(self):
        result = {**_ok("broker_update"), "ok": False, "error_code": "verb_incomplete",
                 "commit": "a" * 40, "dry_run": "", "applied": False, "apply_report": "apply failed; services left stopped",
                 "before": {"TSaRPushBroker": 4, "TSaRPushClient": 4}, "after": {"TSaRPushBroker": 1, "TSaRPushClient": 1},
                 "errors": {}}
        self.assertEqual(runner.check(result, "a" * 32), result)

    def test_an_ordinary_ok_false_result_without_verb_incomplete_is_base_only(self):
        """ok:false with any other error_code is run_once's own except branch (a crash): BASE only, verb fields refused."""
        result = {**_ok("broker_services"), "ok": False, "error_code": "verb_failed", "op": "stop"}
        with self.assertRaises(runner.RunnerError):
            runner.check(result, "a" * 32)

    def test_failed_result_is_checked_against_base_only_even_for_a_known_verb(self):
        failed = {"nonce": "a" * 32, "verb": "broker_update", "ok": False, "ts": 1, "error_code": "verb_failed",
                 "error_class": "other", "winerror": 0}
        self.assertEqual(runner.check(failed, "a" * 32), failed)


class Read(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        (self.root / "outbox").mkdir()

    def test_missing_result_is_none(self):
        self.assertIsNone(runner.read("a" * 32, root=self.root))

    def test_present_result_is_checked_and_returned(self):
        result = _ok("service_query", services=[])
        (self.root / "outbox" / ("a" * 32 + ".json")).write_text(json.dumps(result))
        self.assertEqual(runner.read("a" * 32, root=self.root), result)

    def test_oversized_result_is_refused_not_parsed(self):
        (self.root / "outbox" / ("a" * 32 + ".json")).write_text("x" * (runner.MAX_RESULT + 1))
        with self.assertRaises(runner.RunnerError):
            runner.read("a" * 32, root=self.root)

    def test_bad_nonce_shape_is_refused(self):
        with self.assertRaises(runner.RunnerError):
            runner.read("not-a-nonce", root=self.root)

    def test_count_left_reads_pending_and_is_zero_with_none_written(self):
        self.assertEqual(runner.count_left(root=self.root), 0)
        (self.root / "outbox" / "_pending.json").write_text(json.dumps({"count_left": 2}))
        self.assertEqual(runner.count_left(root=self.root), 2)

    def test_count_left_refuses_an_unreadable_pending_file_by_name(self):
        (self.root / "outbox" / "_pending.json").write_text("not json")
        with self.assertRaises(runner.RunnerError):
            runner.count_left(root=self.root)


class PushAuditCheck(unittest.TestCase):
    """The room's allowlist for push_audit refuses what the elevated side must never produce."""
    ROW = {"id": "a" * 32, "oid": "b" * 40, "admitted": 1, "dispatched": 0, "completed": 2, "status": "refused",
           "reason": "approval_pending", "before_oid": "", "after_oid": "", "readback": "none"}

    def result(self, **over):
        fields = {"scope": runner.AUDIT_SCOPE, "attempts": [dict(self.ROW)], "unfinished": 0, "grants": [],
                  "outbox": {"room": 0, "phone": 0}, "bound": False}
        return _ok("push_audit", **{**fields, **over})

    def test_a_well_formed_result_passes(self):
        self.assertEqual(runner.check(self.result(), "a" * 32)["verb"], "push_audit")

    def test_a_copied_string_a_bad_code_bad_hex_or_too_many_rows_is_refused(self):
        for over in ({"attempts": [{**self.ROW, "reason": "approval pending; resubmit after the tap"}]},
                     {"attempts": [{**self.ROW, "status": "approved"}]},
                     {"attempts": [{**self.ROW, "oid": "B" * 40}]},
                     {"attempts": [{**self.ROW, "after_oid": "b" * 39}]},
                     {"attempts": [{**self.ROW, "admitted": True}]},
                     {"attempts": [{**self.ROW, "repo": "o/r"}]},
                     {"attempts": [dict(self.ROW)] * 9},
                     {"scope": "anything"},
                     {"outbox": {"room": 0}},
                     {"bound": 1}):
            with self.subTest(over=sorted(over)), self.assertRaises(runner.RunnerError):
                runner.check(self.result(**over), "a" * 32)


if __name__ == "__main__":
    unittest.main()
