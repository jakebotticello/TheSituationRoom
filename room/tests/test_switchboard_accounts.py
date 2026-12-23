"""GitHub Settings enrollment: mocked runner only; no task, broker store or real key is touched."""
import contextlib
import io
import json
import pathlib
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import db, runner, runner_poll, switchboard, switchboard_accounts as accounts
from room.store import Store
from room.tests.switchboard_flags import FLAGS_OFF

NONCE = "a" * 32
PUB = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + "A" * 43 + " tsar-broker:work"


def public_result(**changes):
    return {"nonce": NONCE, "verb": runner.ACCOUNT_VERB, "ok": True, "ts": 1, "error_code": "none",
            "error_class": "none", "winerror": 0, "account": "work", "owner": "octo",
            "state": "created", "refusal": "none", "pub": PUB, **changes}


class Enrollment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        self.room = types.SimpleNamespace(log=self.log, arc="accounts-test")
        self.host = types.SimpleNamespace(steward_room=lambda: (self.room, self.store))
        self.server = types.SimpleNamespace(host=self.host)
        self.submit = self.enterContext(mock.patch.object(runner, "submit", return_value=NONCE))
        self.start = self.enterContext(mock.patch.object(runner, "start", return_value=(True, 0)))
        self.read = self.enterContext(mock.patch.object(runner, "read", return_value=None))

    def call(self, fn=accounts.enroll, body=None, query=None, caller=switchboard.Machine(), server=None):
        request = switchboard.Request("POST" if fn is accounts.enroll else "GET", accounts.PATH,
                                      query or {}, {}, server or self.server,
                                      json.dumps({"label": "work", "owner": "OcTo"} if body is None else body).encode())
        with contextlib.redirect_stdout(io.StringIO()):
            status, _, raw = fn(request, caller)
        return status, json.loads(raw)

    def result(self, nonce=NONCE, **kwargs):
        return self.call(accounts.result, query={"nonce": nonce}, **kwargs)

    def test_fixed_submit_lowercases_owner_and_records_identity_before_task_start(self):
        def start():
            meta = self.log.by_kind("runner_submit", arc=self.room.arc)[0]["meta"]
            self.assertEqual({k: meta[k] for k in ("nonce", "feature", "label", "owner", "verb")},
                             {"nonce": NONCE, "feature": accounts.FEATURE, "label": "work", "owner": "octo", "verb": runner.ACCOUNT_VERB})
            return True, 0
        self.start.side_effect = start
        self.assertEqual(self.call(), (202, {"nonce": NONCE, "label": "work", "owner": "octo", "started": True, "outcome": "pending"}))
        self.submit.assert_called_once_with(runner.ACCOUNT_VERB, {"account_id": "work", "owner": "octo"})
        self.assertIs(self.log.by_kind("runner_start", arc=self.room.arc)[0]["meta"]["started"], True)
        self.assertEqual(self.result()[1]["outcome"], "pending")

    def test_exact_fields_and_patterns_refuse_before_any_submission(self):
        for body in ({"label": "work", "owner": "octo", "verb": "selftest"}, {"unknown": True},
                     {}, [], {"label": "work"}, {"label": "a/b", "owner": "octo"},
                     {"label": True, "owner": "octo"}, {"label": "work", "owner": ".."},
                     {"label": "work", "owner": "bad owner"}):
            status, out = self.call(body=body)
            self.assertEqual(status, 400, body)
            for extra in set(body) - {"label", "owner"} if isinstance(body, dict) else ():
                self.assertIn(extra, out["error"])
        self.assertEqual(self.call(query={"verb": "selftest"})[0], 400)
        self.submit.assert_not_called()
        self.start.assert_not_called()

    def test_no_machine_or_no_composed_steward_means_no_submission(self):
        for caller in (None, switchboard.Room("steward"), switchboard.Room("guest")):
            self.assertEqual(self.call(caller=caller)[0], 401)
        for server in (types.SimpleNamespace(), types.SimpleNamespace(host=types.SimpleNamespace(steward_room=lambda: None))):
            self.assertEqual(self.call(server=server)[0], 503)
        self.submit.assert_not_called()

    def test_result_is_confined_to_this_features_recorded_submission(self):
        self.assertEqual(self.result()[0], 404)
        db.record(self.log, self.store, frm="oc", to=["room"], kind="system", arc=self.room.arc,
                  body="other runner submission", meta={"event": "runner_submit", "verb": runner.ACCOUNT_VERB, "nonce": NONCE})
        self.assertEqual(self.result()[0], 404)
        self.read.assert_not_called()
        self.assertEqual(self.result("../elsewhere")[0], 400)
        self.assertEqual(self.call(accounts.result, query={"nonce": NONCE, "root": "other"})[0], 400)
        self.call()
        self.assertEqual(self.result()[0], 200)
        self.read.assert_called_once_with(NONCE)
        self.assertEqual((self.submit.call_count, self.start.call_count), (1, 1))

    def test_created_and_present_return_only_a_bound_public_line(self):
        self.call()
        for state in ("created", "present"):
            self.read.return_value = public_result(state=state)
            self.assertEqual(self.result(), (200, {"nonce": NONCE, "label": "work", "owner": "octo", "outcome": state, "pub": PUB}))
        self.assertEqual(self.result()[1]["pub"], PUB)
        self.assertEqual((self.submit.call_count, self.start.call_count), (1, 1))

    def test_mismatched_or_invalid_results_never_report_success(self):
        self.call()
        changes = ({"nonce": "b" * 32}, {"verb": "service_query"}, {"account": "other"}, {"owner": "other"},
                   {"owner": "OcTo"}, {"pub": PUB.replace("tsar-broker:work", "tsar-broker:other")},
                   {"pub": ""}, {"pub": "raw output"}, {"refusal": "id_taken"}, {"state": "refused"},
                   {"private_path": "MUST_NOT_LEAK"}, {"ok": False})
        for change in changes:
            self.read.return_value = public_result(**change)
            status, out = self.result()
            self.assertNotIn(out.get("outcome"), ("created", "present"), change)
            self.assertNotIn("pub", out, change)
            self.assertNotIn("MUST_NOT_LEAK", json.dumps(out))

    def test_fixed_conflicts_are_refusals_and_do_not_repair_or_resubmit(self):
        self.call()
        for refusal in runner.ACCOUNT_REFUSALS[1:]:
            self.read.return_value = public_result(ok=False, error_code="verb_incomplete", state="refused", refusal=refusal, pub="")
            self.assertEqual(self.result()[1]["outcome"], "refused")
            self.assertEqual(self.result()[1]["refusal"], refusal)
        self.assertEqual((self.submit.call_count, self.start.call_count), (1, 1))

    def test_start_failure_and_timeout_are_unknown_but_late_results_are_read(self):
        self.start.return_value = False, -1
        self.assertEqual(self.call()[1]["outcome"], "unknown")
        self.assertEqual(self.result()[1]["outcome"], "unknown")
        submitted = self.log.by_kind("runner_submit", arc=self.room.arc)[0]
        poll = runner_poll.RunnerPoll(self.log, self.store, self.room.arc)
        poll.pass_(now=runner_poll._epoch(submitted["ts"]) + runner_poll.NO_RESULT_S + 1, reader=lambda nonce: None)
        self.assertEqual(len(self.log.by_kind("runner_no_result", arc=self.room.arc)), 1)
        self.assertEqual(self.result()[1]["outcome"], "unknown")
        self.read.return_value = public_result(state="present")
        self.assertEqual(self.result()[1]["outcome"], "present")
        self.assertEqual((self.submit.call_count, self.start.call_count), (1, 1))

    def test_a_started_request_can_time_out_before_the_poll_receipt_arrives(self):
        self.call()
        submitted = self.log.by_kind("runner_submit", arc=self.room.arc)[0]
        with mock.patch.object(accounts.time, "time", return_value=runner_poll._epoch(submitted["ts"]) + runner_poll.NO_RESULT_S):
            self.assertEqual(self.result()[1]["outcome"], "unknown")
        self.assertEqual(self.log.by_kind("runner_no_result", arc=self.room.arc), [])

    def test_runner_errors_are_fixed_public_failures_without_raw_output(self):
        self.submit.side_effect = OSError("MUST_NOT_LEAK")
        self.assertEqual(self.call()[0], 503)
        self.start.assert_not_called()
        self.submit.side_effect = None
        self.start.side_effect = OSError("MUST_NOT_LEAK")
        self.assertEqual(self.call()[1]["outcome"], "unknown")
        self.read.side_effect = runner.RunnerError("MUST_NOT_LEAK")
        status, out = self.result()
        self.assertEqual(status, 503)
        self.assertNotIn("MUST_NOT_LEAK", json.dumps(out))
        for kind in ("runner_submit", "runner_start"):
            self.assertNotIn("MUST_NOT_LEAK", json.dumps(self.log.by_kind(kind, arc=self.room.arc)))

    def test_an_unrecorded_submission_never_starts_the_task(self):
        with mock.patch.object(accounts, "_record", side_effect=OSError("MUST_NOT_LEAK")):
            status, out = self.call()
        self.assertEqual(status, 503)
        self.assertIn("may be queued", out["error"])
        self.assertNotIn("MUST_NOT_LEAK", json.dumps(out))
        self.start.assert_not_called()

    def test_failed_start_receipt_keeps_the_recorded_nonce_for_public_result_reads(self):
        record = accounts._record
        def fail_start(room, store, event, nonce, **fields):
            if event == "runner_start":
                raise OSError("MUST_NOT_LEAK")
            return record(room, store, event, nonce, **fields)
        with mock.patch.object(accounts, "_record", side_effect=fail_start):
            status, out = self.call()
        self.assertEqual((status, out), (202, {"nonce": NONCE, "label": "work", "owner": "octo", "outcome": "unknown", "started": True}))
        self.assertEqual(self.result()[1]["outcome"], "pending")
        self.read.return_value = public_result(state="present")
        self.assertEqual(self.result()[1]["pub"], PUB)
        self.assertEqual((self.submit.call_count, self.start.call_count), (1, 1))
        self.assertEqual(len(self.log.by_kind("runner_submit", arc=self.room.arc)), 1)
        self.assertEqual(self.log.by_kind("runner_start", arc=self.room.arc), [])

    def test_an_unreadable_submission_time_stays_unconfirmed(self):
        self.call()
        with mock.patch.object(accounts.clock, "stamp_epoch", return_value=None):
            status, out = self.result()
        self.assertEqual(status, 503)
        self.assertNotIn("pub", out)


class FrameRoutes(unittest.TestCase):
    def test_frame_connection_and_exact_write_origin_are_required_and_no_generic_route_exists(self):
        submit = self.enterContext(mock.patch.object(runner, "submit"))
        gate = mock.Mock(return_value=(False, "not frame-owned"))
        server = switchboard.Switchboard(port=0, flags=FLAGS_OFF, machine_gate=gate)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        origin = switchboard.page_origin(server)
        self.assertEqual(server.router.routes[("POST", accounts.PATH)][1], "machine")
        self.assertEqual(server.router.routes[("GET", accounts.PATH + "/result")][1], "machine")
        self.assertIsNone(server.router.lookup("POST", "/api/runner")[0])
        with mock.patch.object(switchboard.registry, "load", return_value={}):
            for path, name in (("/github-accounts", "github-accounts.html"), ("/github-accounts.mjs", "github-accounts.mjs")):
                with urllib.request.urlopen(origin + path, timeout=5) as page:
                    self.assertEqual(page.status, 200)
                    self.assertEqual(page.headers["Cache-Control"], "no-store")
                    self.assertEqual(page.read(), (switchboard.ASSET_DIR / name).read_bytes())
        def request(headers, method="POST"):
            req = urllib.request.Request(origin + accounts.PATH + ("/result?nonce=" + NONCE if method == "GET" else ""),
                                         data=b"{}" if method == "POST" else None, method=method, headers=headers)
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(req, timeout=5)
            return caught.exception.code
        for headers in ({}, {"Authorization": "Bearer chair-fixture"}, {"Origin": "http://elsewhere"}):
            self.assertEqual(request(headers), 401)
        self.assertEqual(request({"Origin": origin}), 401)
        self.assertEqual(request({}, "GET"), 401)
        gate.return_value = True, "frame-owned"
        self.assertEqual(request({"Origin": "http://elsewhere"}), 401)
        self.assertEqual(request({"Origin": origin}), 400)
        submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
