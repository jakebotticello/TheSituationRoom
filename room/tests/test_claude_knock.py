"""The Claude guest knock helper (orch#106, room/claude_knock.py): the session id is its only input, a session that is not
running or has no Remote Control is refused before any credential read, one fixed POST goes to one fixed URL, a redirect is
refused, and the answer is an exit code whose printed reason never carries the token or a response body. All fakes: no real
registry, credential or HTTP.

    python -m unittest room.tests.test_claude_knock
"""
import contextlib
import email.message
import io
import json
import pathlib
import tempfile
import unittest
import urllib.error
import urllib.request
import urllib.response
from unittest import mock

from room import claude_knock as ck

SESSION = "72e396de-c0a4-415d-9548-ead482c71a13"
STARTED = 133000000000000000


class FakeHTTPS(urllib.request.HTTPSHandler):
    """Stands in for the network: a subclass, so build_opener drops the real HTTPSHandler. Records every request."""

    def __init__(self, code=200, raise_=None, location=None):
        super().__init__()
        self.code, self.raise_, self.location, self.seen = code, raise_, location, []

    def https_open(self, req):
        self.seen.append(req)
        if self.raise_:
            raise self.raise_
        headers = email.message.Message()
        if self.location:
            headers["Location"] = self.location
        resp = urllib.response.addinfourl(io.BytesIO(b'{"results": [{"event_id": "tok-SECRET-body"}]}'), headers,
                                          req.full_url, self.code)
        resp.msg = "msg"
        return resp


class Knock(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        (self.dir / "sessions").mkdir()
        self.creds = self.dir / ".credentials.json"
        self.account = self.dir / ".claude.json"
        self.creds.write_text(json.dumps({"claudeAiOauth": {"accessToken": "tok-SECRET"}}), encoding="utf-8")
        self.account.write_text(json.dumps({"oauthAccount": {"organizationUuid": "org-1"}}), encoding="utf-8")
        self.https = FakeHTTPS()
        self.running = {41: STARTED}
        for name, value in (("SESSIONS", self.dir / "sessions"), ("CREDENTIALS", self.creds), ("ACCOUNT", self.account),
                            ("_process_started", lambda pid: self.running.get(pid)),
                            ("_opener", lambda: urllib.request.build_opener(ck._NoRedirect, self.https))):
            patcher = mock.patch.object(ck, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def record(self, pid=41, proc=STARTED, bridge="session_ABC123", updated=1, session=SESSION):
        rec = {"pid": pid, "procStart": str(proc), "sessionId": session, "updatedAt": updated}
        if bridge is not None:
            rec["bridgeSessionId"] = bridge
        (self.dir / "sessions" / f"{pid}-{updated}.json").write_text(json.dumps(rec), encoding="utf-8")

    def knock(self, argv=(SESSION,)):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ck.main(list(argv))
        printed = out.getvalue()
        self.assertEqual(printed, f"{code}: {ck.REASONS[code]}\n")
        self.assertNotIn("tok-SECRET", printed, "no token and no response body on stdout")
        return code

    def test_a_knock_is_one_fixed_post_to_the_fixed_url_for_the_newest_live_record(self):
        self.record(bridge="session_OLD", updated=1)
        self.record(bridge="session_ABC123", updated=5)
        self.assertEqual(self.knock(), 0)
        (req,) = self.https.seen
        self.assertEqual((req.get_method(), req.full_url),
                         ("POST", "https://api.anthropic.com/v1/code/sessions/cse_ABC123/events"))
        self.assertEqual((req.get_header("Authorization"), req.get_header("X-organization-uuid"),
                          req.get_header("Anthropic-beta")), ("Bearer tok-SECRET", "org-1", ck.BETA))
        (event,) = json.loads(req.data)["events"]
        self.assertEqual(event["payload"]["message"], {"role": "user", "content": ck.TEXT})
        self.assertEqual(event["payload"]["session_id"], "session_ABC123")

    def test_arguments_other_than_one_lowercase_uuid_are_refused_with_nothing_read(self):
        with mock.patch.object(ck, "_bridge_for") as bridge_for:
            for argv in ((), (SESSION, SESSION), (SESSION.upper(),), ("not-a-uuid",), (SESSION + "x",)):
                with self.subTest(argv=argv):
                    self.assertEqual(self.knock(argv), 2)
            bridge_for.assert_not_called()
        self.assertEqual(self.https.seen, [])

    def test_a_session_not_running_is_refused_before_the_credential_is_read(self):
        cases = (("no record", lambda: self.record(session="0" * 8 + SESSION[8:]), 3),
                 ("dead pid", lambda: self.record(pid=77), 3),
                 ("reused pid", lambda: self.record(proc=STARTED + 1), 3),
                 ("no Remote Control", lambda: self.record(bridge=None), 4),
                 ("bad bridge", lambda: self.record(bridge="session_../evil"), 4))
        for label, setup, code in cases:
            with self.subTest(label):
                for f in (self.dir / "sessions").glob("*.json"):
                    f.unlink()
                setup()
                with mock.patch.object(ck, "_auth") as auth:
                    self.assertEqual(self.knock(), code)
                    auth.assert_not_called()
        self.assertEqual(self.https.seen, [])

    def test_a_missing_credential_or_org_is_refused_with_no_post(self):
        self.record()
        for path, body in ((self.creds, "{}"), (self.account, json.dumps({"oauthAccount": {"organizationUuid": ""}}))):
            with self.subTest(path=path.name):
                good = path.read_text(encoding="utf-8")
                path.write_text(body, encoding="utf-8")
                self.assertEqual(self.knock(), 5)
                path.write_text(good, encoding="utf-8")
        self.creds.unlink()
        self.assertEqual(self.knock(), 5)
        self.assertEqual(self.https.seen, [])

    def test_http_failures_each_have_their_own_code_and_a_redirect_is_never_followed(self):
        self.record()
        for https, code in ((FakeHTTPS(401), 6), (FakeHTTPS(500), 7), (FakeHTTPS(202), 7),
                            (FakeHTTPS(302, location="https://elsewhere.example/steal"), 10),
                            (FakeHTTPS(raise_=urllib.error.URLError("tok-SECRET down")), 8)):
            with self.subTest(code=https.code, raise_=https.raise_):
                self.https = https
                self.assertEqual(self.knock(), code)
                self.assertEqual([r.full_url for r in https.seen],
                                 ["https://api.anthropic.com/v1/code/sessions/cse_ABC123/events"], "one request, never a second")

    def test_an_unexpected_error_is_code_9_and_its_text_is_not_printed(self):
        with mock.patch.object(ck, "_bridge_for", side_effect=RuntimeError("tok-SECRET")):
            self.assertEqual(self.knock(), 9)


    # check(session, pid, proc_start): the arming test a join makes. One registry file, <pid>.json, must be exactly this session at
    # exactly this start, its process running, with a bridge. File reads only: no credential, no HTTP.
    def put(self, pid=41, **over):
        rec = {"pid": pid, "procStart": STARTED, "sessionId": SESSION, "bridgeSessionId": "session_ABC123", **over}
        (self.dir / "sessions" / f"{pid}.json").write_text(json.dumps({k: v for k, v in rec.items() if v is not None}), encoding="utf-8")

    def test_the_exact_record_of_a_running_process_with_a_bridge_passes_and_reads_no_credential(self):
        self.put()
        self.creds.unlink()
        self.assertIsNone(ck.check(SESSION, 41, STARTED))
        self.assertEqual(self.https.seen, [])

    def test_a_procstart_stored_as_text_still_matches(self):
        self.put(procStart=str(STARTED))
        self.assertIsNone(ck.check(SESSION, 41, STARTED))

    def test_any_mismatch_or_a_dead_process_or_no_file_is_code_3(self):
        self.put()
        for args in ((SESSION.replace("7", "8"), 41, STARTED), (SESSION, 41, STARTED + 1), (SESSION, 42, STARTED)):
            with self.subTest(args=args):
                self.assertEqual(ck.check(*args), 3)
        self.running.clear()
        self.assertEqual(ck.check(SESSION, 41, STARTED), 3)
        for pid in (None, True, 0, "41", -1):
            with self.subTest(pid=pid):
                self.assertEqual(ck.check(SESSION, pid, STARTED), 3)
        self.put(pid=43, procStart=None)
        self.running[43] = STARTED
        self.assertEqual(ck.check(SESSION, 43, STARTED), 3, "a record with no procStart is not a match")
        (self.dir / "sessions" / "44.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(ck.check(SESSION, 44, STARTED), 3)

    def test_a_record_whose_pid_field_names_another_process_is_code_3(self):
        self.put(pid=41)
        (self.dir / "sessions" / "45.json").write_text((self.dir / "sessions" / "41.json").read_text(encoding="utf-8"), encoding="utf-8")
        self.running[45] = STARTED
        self.assertEqual(ck.check(SESSION, 45, STARTED), 3)

    def test_no_bridge_or_a_malformed_one_is_code_4(self):
        for bridge in (None, "", "bridge_x", 7):
            with self.subTest(bridge=bridge):
                self.put(bridgeSessionId=bridge)
                self.assertEqual(ck.check(SESSION, 41, STARTED), 4)


if __name__ == "__main__":
    unittest.main()
