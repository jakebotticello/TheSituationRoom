"""T3 S3b-1 (design r2 §4): the switchboard long-polls the owner's bot and spools the owner's texts, with no room identity of its own.

    python -m unittest room.tests.test_switchboard_telegram
"""
import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import config, switchboard, switchboard_telegram, telegram
from room import flags as flag_file
from room import telegram_route as route
from room.tests.test_telegram import TOKEN, UID, FakeApi, update

BOTID = TOKEN.split(":")[0]
ACCT = route.account(BOTID, UID)


class Tripwire:
    """A config value that fails the test the moment anything uses it: str, compare, hash, truth, path, attribute."""

    def __init__(self, name):
        self._name = name

    def _boom(self, *args, **kwargs):
        raise AssertionError(f"config.{self._name} was read by the switchboard's poller")

    __str__ = __repr__ = __eq__ = __hash__ = __bool__ = __fspath__ = __truediv__ = __rtruediv__ = __getattr__ = _boom


class Rig(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)                       # registered first, so it runs last: after the poll lock is released
        self.tmp = pathlib.Path(tmp.name)
        self.pairing = self.tmp / "secret" / "pairing.json"
        self.spool = self.tmp / "spool"
        self.api, self.rooms, self.live = FakeApi(), ["tsar", "kestrel"], True
        self.poller = None

    def pair(self, text=None):
        self.pairing.parent.mkdir(parents=True, exist_ok=True)
        self.pairing.write_text(text or json.dumps({"token": TOKEN, "user_id": UID}), encoding="utf-8")

    def make(self):
        self.poller = switchboard_telegram.Poller(api=self.api, probe=lambda room: self.live, path=self.pairing, shared=self.spool,
                                                  rooms=lambda: list(self.rooms), legacy=lambda: {})
        self.addCleanup(self.poller._release)
        return self.poller

    def poisoned(self):
        stack = contextlib.ExitStack()
        for name in ("PROJECT", "ROOM_HOME", "ROOM_TAG"):
            stack.enter_context(mock.patch.object(config, name, Tripwire(name)))
        self.addCleanup(stack.close)
        return stack

    def spooled(self, room):
        return [(uid, env) for _, uid, _, env in route.pending(self.spool, room)]


class Poll(Rig):
    def test_a_poll_pass_spools_the_text_for_the_named_room_and_moves_the_offset_with_config_poisoned(self):
        self.pair()
        self.api.batches.append([update(7, "@kestrel hello")])
        poller = self.make()
        with self.poisoned():
            self.assertEqual(poller.pass_(), 1)
        self.assertEqual(self.spooled("kestrel"), [(7, {"text": "hello", "how": "prefix"})])
        self.assertEqual((route.offset(self.spool, BOTID), self.spooled("tsar")), (8, []))
        self.assertEqual(self.api.sent(), [])                      # a delivered text sends nothing back

    def test_an_unaddressed_text_is_routed_by_the_running_rooms_never_to_the_poller_or_to_tsar_by_default(self):
        self.pair()
        self.rooms, self.live = ["tsar", "kestrel"], True
        self.api.batches.append([update(1, "no address")])
        with self.poisoned():
            self.make().pass_()
        self.assertEqual((self.spooled("tsar"), self.spooled("kestrel")), ([], []))
        self.assertIn("no default room", self.api.sent()[0])
        self.rooms, self.live = ["tsar"], False
        self.api.calls.clear()
        self.api.batches.append([update(2, "still none")])
        self.poller.retry_at = 0.0
        self.poller.pass_()
        self.assertIn("no registered room is running", self.api.sent()[0])      # the poller itself is not a live room

    def test_a_poll_lock_held_elsewhere_means_no_getUpdates(self):
        self.pair()
        other = route.PollLock(self.spool, BOTID)
        self.assertTrue(other.try_acquire())
        self.addCleanup(other.release)
        self.assertEqual(self.make().pass_(), 0)
        self.assertEqual([m for _, m, _ in self.api.calls], [])

    def test_the_queue_status_names_why_the_poller_is_not_polling_with_no_pairing_or_token_in_it(self):
        request = switchboard.Request("GET", "/api/telegram/queue", {}, {}, None)
        poller = self.make()
        with mock.patch.object(switchboard_telegram, "POLLER", poller), mock.patch.object(route, "root", return_value=self.spool):
            def status():
                code, _, data = switchboard_telegram.queue_route(request, switchboard.Machine())
                return code, json.loads(data)["poller"]
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                poller.pass_()                                             # no pairing yet
                self.assertEqual(status()[1]["why"], "no Telegram pairing is configured")
                self.pair()
                other = route.PollLock(self.spool, BOTID)
                self.assertTrue(other.try_acquire())
                self.addCleanup(other.release)
                poller.pass_()
                self.assertIn("held by another process", status()[1]["why"])
                other.release()
                self.api.fail["getUpdates"] = f"HTTP 502 for {TOKEN}"
                poller.pass_()
                self.assertIn("backing off after 1 failed polls", status()[1]["why"])
                del self.api.fail["getUpdates"]
                poller.retry_at = 0.0
                poller.pass_()
            code, got = status()
            self.assertEqual((code, got["polling"], got["why"]), (200, True, None))
            self.assertNotIn(TOKEN, json.dumps(got) + err.getvalue())
            self.assertIn("telegram not polling: no Telegram pairing is configured", err.getvalue())    # one line per change, on stderr

    def test_a_poll_failure_backs_off_and_is_named_on_stderr_not_in_a_log(self):
        self.pair()
        self.api.fail["getUpdates"] = f"HTTP 502 for {TOKEN}"
        poller = self.make()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(poller.pass_(), 0)
        self.assertIn("telegram polling is down", err.getvalue())
        self.assertNotIn(TOKEN, err.getvalue())
        self.assertGreater(poller.retry_at, 0)

    def test_no_pairing_polls_nothing_and_a_malformed_one_is_named_without_its_text(self):
        poller = self.make()
        self.assertEqual(poller.pass_(), 0)
        self.pair('{"token": "nope"')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(poller.pass_(), 0)
        self.assertIn("malformed", err.getvalue())
        self.assertNotIn("nope", err.getvalue())
        self.assertEqual(self.api.calls, [])

    def test_a_spool_write_failure_leaves_the_offset_so_the_text_comes_again(self):
        self.pair()
        self.api.batches.append([update(5, "@kestrel x")])
        poller = self.make()
        err = io.StringIO()
        with mock.patch.object(route, "put", side_effect=OSError("disk")), contextlib.redirect_stderr(err):
            poller.pass_()
        self.assertEqual((route.offset(self.spool, BOTID), "the offset stays" in err.getvalue()), (0, True))


class Thread(Rig):
    def test_the_thread_polls_releases_the_lock_at_stop_and_reports_a_repeated_failure_once(self):
        self.pair()
        self.api.batches.append([update(3, "@kestrel hi")])
        stop, err = threading.Event(), io.StringIO()
        with mock.patch.object(telegram, "POLL_S", 0.01), contextlib.redirect_stderr(err):
            thread = switchboard_telegram.start(stop, self.make())
            deadline = time.time() + 5
            while not self.spooled("kestrel") and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(self.spooled("kestrel")), 1)
            with mock.patch.object(self.poller, "_poll", side_effect=ValueError(f"boom {TOKEN}")):
                time.sleep(0.2)
            stop.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        lines = [line for line in err.getvalue().splitlines() if "poll pass failed" in line]
        self.assertEqual(len(lines), 1)
        self.assertNotIn(TOKEN, err.getvalue())
        again = route.PollLock(self.spool, BOTID)
        self.assertTrue(again.try_acquire())                          # released at stop
        again.release()


class SentApi(FakeApi):
    """sendMessage answers a message id, as the Bot API does, so the route ledger has something to record."""

    def __call__(self, token, method, params, timeout):
        result = super().__call__(token, method, params, timeout)
        return {"message_id": 99} if method == "sendMessage" else result


class Send(Rig):
    def setUp(self):
        super().setUp()
        self.pair()
        self.api = SentApi()
        for patch in (mock.patch.object(switchboard_telegram, "API", self.api), mock.patch.object(telegram, "pairing_path", lambda: self.pairing),
                      mock.patch.dict(os.environ, {"TELEGRAM_ROOT": str(self.spool)}),
                      mock.patch.object(telegram.registry, "load", return_value={"tsar": {}, "kestrel": {}})):
            patch.start()
            self.addCleanup(patch.stop)

    def post(self, body, caller=switchboard.Room("kestrel")):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        status, _, data = switchboard_telegram.send_route(switchboard.Request("POST", "/api/telegram/send", {}, {}, None, raw), caller)
        return status, json.loads(data)

    def test_a_say_to_the_phone_is_prefixed_with_the_credentials_room_and_ledgered_under_it_with_config_poisoned(self):
        with self.poisoned():
            self.assertEqual(self.post({"text": "hi", "reply": False, "ref": "room:7"}), (200, {"sent": True}))
        self.assertEqual(self.api.sent(), ["[kestrel] hi"])
        self.assertEqual(route._sent(self.spool, ACCT), [(99, "kestrel")])          # the caller's room, never tsar

    def test_the_switchboard_sends_direct_even_beside_a_via_switchboard_steward_in_one_process(self):
        """room.host binds ROOM_TELEGRAM_VIA_SWITCHBOARD=1 for its Steward, and config is process-wide (Fable F1, 577967): the switchboard's
        own send never takes the forwarding branch back to itself."""
        with mock.patch.object(telegram.config, "TELEGRAM_VIA_SWITCHBOARD", True), \
                mock.patch.object(telegram, "_via_switchboard", side_effect=AssertionError("posted to itself")):
            self.assertEqual(self.post({"text": "hi", "reply": False, "ref": "room:7"}), (200, {"sent": True}))
        self.assertEqual(self.api.sent(), ["[kestrel] hi"])

    def test_a_long_say_is_cut_with_a_pointer_to_its_ref(self):
        self.post({"text": "x" * (telegram.MESSAGE_MAX + 50), "reply": False, "ref": "room:9"})
        text = self.api.sent()[0]
        self.assertEqual((len(text), text.endswith("room:9]")), (telegram.MESSAGE_MAX, True))

    def test_a_reply_for_the_pairings_account_is_sent_as_is_and_never_ledgered(self):
        with self.poisoned():
            self.assertEqual(self.post({"text": "No OC is seated in kestrel.", "reply": True, "account": ACCT}), (200, {"sent": True}))
        self.assertEqual((self.api.sent(), route._sent(self.spool, ACCT)), (["No OC is seated in kestrel."], []))

    def test_a_reply_for_another_account_is_refused_by_name_and_sends_nothing(self):
        status, out = self.post({"text": "x", "reply": True, "account": route.account("555", UID)})
        self.assertEqual(status, 409)
        self.assertIn("different Telegram account", out["error"])
        self.assertEqual(self.api.calls, [])

    def test_a_bad_body_is_refused_by_name_before_anything_is_sent(self):
        for body in ({"text": "x", "reply": True}, {"text": "x", "reply": True, "account": ACCT, "ref": "r"},
                     {"text": "x", "reply": False}, {"text": "x", "reply": False, "ref": "r", "account": ACCT},
                     {"text": " ", "reply": False, "ref": "r"}, {"text": "x", "reply": "no", "ref": "r"},
                     {"text": "x", "reply": False, "ref": "r" * 65}, {"text": "x" * (telegram.MESSAGE_MAX + 1), "reply": True, "account": ACCT},
                     {"text": "x", "reply": False, "ref": "r", "chat_id": 5}, {"text": "x"}, b"not json"):
            with self.subTest(body=body):
                self.assertEqual(self.post(body)[0], 400)
        self.assertEqual(self.api.calls, [])

    def test_only_a_room_credential_sends(self):
        for caller in (None, switchboard.Machine()):
            self.assertEqual(self.post({"text": "x", "reply": False, "ref": "r"}, caller)[0], 401)
        self.assertEqual(self.api.calls, [])

    def test_no_pairing_and_a_malformed_one_are_named_503s_and_a_bot_failure_is_a_scrubbed_502(self):
        self.pairing.write_text('{"token": "nope"', encoding="utf-8")
        status, out = self.post({"text": "x", "reply": False, "ref": "r"})
        self.assertEqual(status, 503)
        self.assertIn("malformed", out["error"])
        self.pairing.unlink()
        self.assertEqual(self.post({"text": "x", "reply": False, "ref": "r"})[0], 503)
        self.pair()
        self.api.fail["sendMessage"] = f"HTTP 500 for {TOKEN}"
        status, out = self.post({"text": "x", "reply": False, "ref": "r"})
        self.assertEqual(status, 502)
        self.assertNotIn(TOKEN, json.dumps(out))


def env_flags(flag):
    """The switchboard's flags with no file and SWITCHBOARD_TELEGRAM set to `flag` (None: unset)."""
    environ = {"SWITCHBOARD_TELEGRAM": flag} if flag else {}
    return flag_file.load(pathlib.Path("no-such-flags.json"), flag_file.SWITCHBOARD_KEYS, environ)


class Wiring(unittest.TestCase):
    def run_main(self, flag):
        fake = mock.Mock(flags=env_flags("1" if flag else None))
        with mock.patch.object(switchboard, "Switchboard", return_value=fake), \
             mock.patch.object(switchboard, "issue_credentials"), mock.patch.object(switchboard_telegram, "start") as start:
            switchboard.main()
        return start

    def test_the_thread_starts_only_with_the_flag(self):
        self.assertEqual(self.run_main(True).call_count, 1)
        self.assertEqual(self.run_main(False).call_count, 0)

    def test_the_send_route_is_registered_for_a_room_credential_only_with_the_flag(self):
        for flag, routes in (("1", {("POST", "/api/telegram/send"): "room",
                                    ("GET", "/api/telegram/queue"): "machine"}), (None, {})):
            router, flags = switchboard.Router(), env_flags(flag)
            for add in switchboard.ROUTE_MODULES:
                add(router.register, flags)
            got = {key: auth for key, (_, auth) in router.routes.items() if key[1].startswith("/api/telegram")}
            self.assertEqual(got, routes, flag)

    def test_flag_off_main_never_loads_room_telegram_or_the_poller(self):
        code = "\n".join(("import pathlib, sys", "from unittest import mock", "from room import flags, switchboard",
                          "flags = flags.load(pathlib.Path('none.json'), flags.SWITCHBOARD_KEYS)",
                          "with mock.patch.object(switchboard, 'Switchboard', return_value=mock.Mock(flags=flags)), mock.patch.object(switchboard, 'issue_credentials'):",
                          "    switchboard.main()",
                          "router = switchboard.Router()",
                          "for add in switchboard.ROUTE_MODULES: add(router.register, flags)",
                          "assert ('POST', '/api/telegram/send') not in router.routes",
                          "assert ('GET', '/api/telegram/queue') not in router.routes",
                          "print(sorted(m for m in ('room.telegram', 'room.switchboard_telegram') if m in sys.modules))"))
        env = {key: value for key, value in os.environ.items() if key != "SWITCHBOARD_TELEGRAM"}
        out = subprocess.run([sys.executable, "-c", code], cwd=pathlib.Path(__file__).resolve().parents[2], env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual((out.returncode, out.stdout.strip().splitlines()[-1:]), (0, ["[]"]), out.stderr)      # the last line; main prints the flags line first


class Queue(Rig):
    def test_frame_auth_refuses_tokens_and_foreign_origin_before_observing_queue(self):
        srv = switchboard.Switchboard(port=0, credentials=mock.Mock(), flags=env_flags("1"),
                                      machine_gate=lambda h: (h.headers.get("X-Test-Frame") == "1", "not a frame"))
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}/api/telegram/queue"
        with mock.patch.object(route, "queue_snapshot", return_value={"bots": []}) as observe:
            for headers in ({}, {"Authorization": "Bearer room-token"},
                            {"X-Test-Frame": "1", "Origin": "http://foreign.invalid"}):
                with self.subTest(headers=headers), self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5)
                self.assertEqual(error.exception.code, 401)
            observe.assert_not_called()
            with urllib.request.urlopen(urllib.request.Request(url, headers={"X-Test-Frame": "1"}), timeout=5) as response:
                self.assertEqual((response.status, json.loads(response.read())),
                                 (200, {"bots": [], "poller": {"polling": False, "why": "the poller has not started"}}))
            observe.assert_called_once_with()

    def test_no_pairing_api_or_poll_lock_is_used_and_metadata_errors_are_named(self):
        route.save_offset(self.spool, BOTID, 8)
        request = switchboard.Request("GET", "/api/telegram/queue", {}, {}, None)
        with mock.patch.object(route, "root", return_value=self.spool), \
             mock.patch.object(telegram, "read_config", side_effect=AssertionError("pairing read")), \
             mock.patch.object(switchboard_telegram, "API", side_effect=AssertionError("Bot API")), \
             mock.patch.object(route, "PollLock", side_effect=AssertionError("poll lock")):
            for caller in (None, switchboard.Room("tsar")):
                self.assertEqual(switchboard_telegram.queue_route(request, caller)[0], 401)
            self.assertEqual(switchboard_telegram.queue_route(request, switchboard.Machine())[0], 200)
            (self.spool / BOTID / "offset").write_text("PRIVATE", encoding="utf-8")
            code, _, data = switchboard_telegram.queue_route(request, switchboard.Machine())
            self.assertEqual((code, json.loads(data)), (503, {"error": "Telegram offset is malformed"}))
            extra = switchboard.Request("GET", request.path, {"bot": "x"}, {}, None)
            self.assertEqual(switchboard_telegram.queue_route(extra, switchboard.Machine())[0], 400)

    @unittest.skipUnless(shutil.which("node"), "node is required for the pure queue renderer")
    def test_queue_renderer_escapes_values_preserves_duplicate_rows_and_refuses_malformed_data(self):
        module = pathlib.Path(__file__).resolve().parents[2] / "web" / "switchboard" / "queue.mjs"
        script = r"""
import assert from 'node:assert/strict';
const {queueView} = await import(process.argv[1]);
const row = {update_id:7, dest_room:'<script>&"', state:'queued', spool_updated_at:'<time>'};
const bot = {bot_id:'<bot>', saved_offset:null, offset_updated_at:null, updates:[row, row]};
const html = queueView({bots:[bot]});
assert(!html.includes('<script>')); assert(html.includes('&lt;script&gt;&amp;&quot;'));
assert(html.includes('&lt;bot&gt;')); assert(html.includes('&lt;time&gt;'));
assert.equal((html.match(/<td>7<\/td>/g) || []).length, 2);
assert(html.includes('filesystem observations')); assert(html.includes('not delivery history'));
assert(queueView({bots:[]}).includes('No Telegram queue metadata'));
for (const data of [null, {}, {bots:[{}]}, {bots:[{...bot, updates:[{...row,state:'unknown'}]}]}])
  assert.throws(() => queueView(data), /unavailable or malformed/);
"""
        result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script, module.as_uri()],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
