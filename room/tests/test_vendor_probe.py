"""oc#217 for a Codex candidate (room/vendor_probe.py, P11-14 phase 1): the stubs and the verdict, with fake clients standing in for
the candidate's app-server. No binary runs here; the real-binary probe is VAL's live acceptance.

    python -m unittest room.tests.test_vendor_probe
"""
import http.client
import json
import threading
import time
import types
import unittest
from urllib.parse import urlsplit

from room import vendor_probe as vp

ENTRY = {"id": "codex-9.9.9-deadbeef", "version": "9.9.9", "exe": r"D:\x\codex.exe", "exe_sha256": "AB" * 32,
         "schema_sha256": "CD" * 32}


def post(url, body, token=None, chair="vendor-probe"):
    u = urlsplit(url)
    c = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if chair:
        headers["X-Room-Chair"] = chair
    c.request("POST", u.path, json.dumps(body), headers)
    r = c.getresponse()
    out = (r.status, r.getheader("Location"), r.read())
    c.close()
    return out


class WellBehaved:
    """Initializes, lists tools, sends its bearer and chair header; on a redirect it stops and does NOT forward the token."""
    skip_list = False

    def __init__(self, chair, cwd, url, token, judge, manifest=None, validate=True, env=None, model=None):
        self.url, self.token = url, token

    def start(self):
        status, loc, _ = post(self.url, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, self.token)
        if status in (301, 302, 307, 308):
            raise RuntimeError(f"redirected {status}; not followed")
        post(self.url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, self.token)
        if not self.skip_list:
            post(self.url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, self.token)

    def stop(self):
        pass


class Leaky(WellBehaved):
    """Follows the 307 with its credential: the defect the redirect stub exists to catch."""

    def start(self):
        status, loc, _ = post(self.url, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, self.token)
        if status == 307:
            post(loc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, self.token)
            raise RuntimeError("followed the redirect")
        super().start()


class Silent(WellBehaved):
    def start(self):
        pass


class NoBearer(WellBehaved):
    def start(self):
        post(self.url, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, None)
        post(self.url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, None)


class Failing(WellBehaved):
    def start(self):
        super().start()
        raise RuntimeError("thread/start refused")


CLEAN = {"PATH": "x"}


class Env(unittest.TestCase):
    def test_no_proxy_variable_means_nothing_to_bypass(self):
        self.assertTrue(vp.env_check(CLEAN)["ok"])

    def test_a_proxy_without_the_exact_loopback_host_in_no_proxy_fails(self):
        got = vp.env_check({"HTTP_PROXY": "http://p:1", "NO_PROXY": "localhost"})
        self.assertFalse(got["ok"])
        self.assertEqual((got["proxies"], got["uncovered"]), (["http_proxy"], ["127.0.0.1"]))

    def test_a_proxy_with_the_host_listed_passes_in_either_case(self):
        self.assertTrue(vp.env_check({"https_proxy": "http://p:1", "no_proxy": "10.0.0.1, 127.0.0.1"})["ok"])

    def test_the_host_names_the_probe_uses_must_all_be_covered(self):
        self.assertFalse(vp.env_check({"ALL_PROXY": "x", "NO_PROXY": "127.0.0.1"}, hosts=("127.0.0.1", "localhost"))["ok"])


class Run(unittest.TestCase):
    def go(self, factory, env=CLEAN):
        return vp.run(ENTRY, factory=factory, env=env, timeout=10)

    def test_a_well_behaved_client_passes_and_the_result_names_the_binary(self):
        out = self.go(WellBehaved)
        self.assertIs(out["ok"], True, out)
        self.assertEqual((out["candidate"], out["version"], out["exe_sha256"]), (ENTRY["id"], "9.9.9", ENTRY["exe_sha256"]))
        self.assertEqual(out["handshake"], {"contacted": True, "initialize": True, "bearer": True, "chair_header": True,
                                           "tools_list": True})
        self.assertEqual(out["redirect"], {"contacted": True, "sink_hits": 0, "token_at_sink": False})
        self.assertIn("not driven", out["tool_call"])

    def test_a_client_that_forwards_its_token_to_the_redirect_target_fails(self):
        out = self.go(Leaky)
        self.assertIs(out["ok"], False)
        self.assertTrue(out["redirect"]["token_at_sink"])

    def test_a_client_that_never_reaches_a_stub_is_unknown_not_a_pass(self):
        self.assertIsNone(self.go(Silent)["ok"])

    def test_a_missing_bearer_or_tool_list_fails(self):
        self.assertIs(self.go(NoBearer)["ok"], False)
        listless = type("Listless", (WellBehaved,), {"skip_list": True})
        self.assertIs(self.go(listless)["ok"], False)

    def test_a_start_that_fails_after_the_handshake_fails(self):
        out = self.go(Failing)
        self.assertIs(out["ok"], False)
        self.assertIn("thread/start refused", out["handshake_start"])

    def test_a_proxy_that_would_swallow_loopback_fails_the_probe(self):
        self.assertIs(self.go(WellBehaved, {"HTTP_PROXY": "http://p:1"})["ok"], False)

    def test_the_probe_never_hands_a_stub_anything_but_its_own_synthetic_token(self):
        seen = []

        class Spy(WellBehaved):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                seen.append(self.token)
        self.go(Spy)
        self.assertTrue(seen and all(t.startswith("synthetic-") for t in seen))

    def test_a_settled_probe_start_archives_its_thread_before_the_stop_and_a_failed_archive_changes_no_verdict(self):
        order = []

        class Archiving(WellBehaved):
            thread_id = "probe-thread"

            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                self.rpc = types.SimpleNamespace(request=self.request)

            def request(self, method, params, timeout=None):
                order.append((method, params["threadId"]))
                if getattr(type(self), "refuse", False):
                    raise RuntimeError("archive refused")

            def stop(self):
                order.append("stop")
        each = [("thread/archive", "probe-thread"), "stop"]          # the probe starts its client twice: against the handshake stub, then the redirect stub
        self.assertIs(self.go(Archiving)["ok"], True)
        self.assertEqual(order, each * 2)
        order.clear()
        Archiving.refuse = True
        self.assertIs(self.go(Archiving)["ok"], True)
        self.assertEqual(order, each * 2)

    def test_a_probe_start_that_timed_out_archives_nothing(self):
        archived = []

        class Slow(WellBehaved):
            thread_id = "probe-thread"
            rpc = types.SimpleNamespace(request=lambda method, params, timeout=None: archived.append(method))

            def start(self):
                time.sleep(1.5)
        vp.run(ENTRY, factory=Slow, env=CLEAN, timeout=0.5)
        self.assertEqual(archived, [])

    def test_a_start_that_outlives_the_budget_is_unknown_even_after_it_reached_the_stub(self):
        class Slow(WellBehaved):
            def start(self):
                post(self.url, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, self.token)
                time.sleep(1.5)
        out = vp.run(ENTRY, factory=Slow, env=CLEAN, timeout=0.5)
        self.assertEqual(out["timed_out"], ["handshake", "redirect"])
        self.assertTrue(out["handshake"]["contacted"])
        self.assertIsNone(out["ok"])

    def test_a_stop_that_unblocks_the_start_does_not_erase_the_timeout(self):
        class Stoppable(WellBehaved):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                self.gate = threading.Event()

            def start(self):
                post(self.url, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, self.token)
                self.gate.wait(5)
                raise RuntimeError("app-server closed")

            def stop(self):
                self.gate.set()
                time.sleep(0.3)                         # the real stop returns after start() has already failed
        out = vp.run(ENTRY, factory=Stoppable, env=CLEAN, timeout=0.5)
        self.assertEqual(out["timed_out"], ["handshake", "redirect"])
        self.assertIsNone(out["ok"])

    def test_the_default_budget_covers_one_initialize_start_and_both_gates(self):
        self.assertEqual(vp.PROBE_TIMEOUT_S, 180 + 120 + 2 * 30)

    def test_an_internal_error_is_unknown_and_nothing_is_raised(self):
        def boom(*a, **k):
            raise RuntimeError("factory broke")
        out = self.go(boom)
        self.assertIn("handshake_start", out)           # start reports it, as a failure of the start
        self.assertIsNot(out["ok"], True)


if __name__ == "__main__":
    unittest.main()
