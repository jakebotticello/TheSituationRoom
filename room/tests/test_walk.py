"""walk390: the mobile walk's request fence (room/walk.py), its room.toml list and the Browser check in mcp._walk. The runner
itself (web/tools/walk.mjs) is web/tests/test_walk_runner.mjs; here a fake runner stands in for it."""
import json
import pathlib
import subprocess
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import config, db, mcp, occupancy, roomconfig, walk
from room.store import Store

URL = "https://example.com/meet"


def cfg(hosts=("example.com",), permissions=("browser",)):
    return roomconfig.RoomConfig(chairs={"cxe1": roomconfig.Chair("codex", roles=("ENG",), permissions=permissions)},
                                 walk_hosts={config.PROJECT: tuple(hosts)} if hosts is not None else {})


class Runner:
    """Records what run() would start and answers like the runner."""
    def __init__(self, answer=None):
        self.calls = []
        self.answer = answer or {"ok": True, "steps": [], "shots": [], "refusals": []}

    def __call__(self, argv, timeout, *, env, data, what):
        self.calls.append({"argv": argv, "timeout": timeout, "env": env, "spec": json.loads(data), "what": what})
        return 0, json.dumps(self.answer), ""


class Fence(unittest.TestCase):
    def setUp(self):
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(cfg()))
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        for name, value in (("ROOM_HOME", pathlib.Path(home.name)), ("SCRATCH", pathlib.Path(home.name) / "_scratch")):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.runner = Runner()

    def run_walk(self, args):
        return walk.run("cxe1", args, runner=self.runner)

    def refused(self, args, words):
        with self.assertRaises(walk.WalkError) as e:
            self.run_walk(args)
        self.assertIn(words, str(e.exception))
        self.assertEqual(self.runner.calls, [], "a refused walk starts nothing")

    def test_a_listed_https_url_runs_with_a_spec_the_daemon_composed(self):
        self.assertEqual(self.run_walk({"url": URL, "steps": [{"op": "shot", "name": "top"}]})["ok"], True)
        (call,) = self.runner.calls
        spec = call["spec"]
        self.assertEqual(spec["hosts"], ["example.com"])
        self.assertEqual(spec["device"]["width"], 390)
        self.assertEqual(pathlib.Path(spec["out_dir"]), config.SCRATCH / "walk" / "cxe1")
        self.assertEqual(pathlib.Path(spec["profile"]).parent, config.ROOM_HOME / "walk")
        self.assertFalse({"ports", "allow", "http"} & set(spec), "the proxy's test seams never come from the daemon")
        self.assertEqual(call["timeout"], walk.TIMEOUT_S)
        self.assertEqual(call["argv"][1], str(walk.RUNNER))

    def test_the_runner_sees_only_the_allowed_environment(self):
        with mock.patch.dict(walk.os.environ, {"ROOM_TOKEN": "r", "ANTHROPIC_API_KEY": "k", "SystemRoot": "C:\\W"}):
            self.run_walk({"url": URL})
        env = {k.upper(): v for k, v in self.runner.calls[0]["env"].items()}     # os.environ's keys are uppercase on Windows
        self.assertLessEqual(set(env), walk.ENV_ALLOW)
        self.assertEqual(env.get("SYSTEMROOT"), "C:\\W", "positive control: an allowed name present reaches the runner")

    def test_urls_off_the_list_or_not_plain_https_are_refused(self):
        for url, words in (("http://example.com/", "only https"), ("https://www.example.com/", "not on room"),
                           ("https://example.com:8443/", "no port"), ("https://u@example.com/", "no user"),
                           ("https://127.0.0.1/", "not on room"), ("https://[::1]/", "not on room"), ("", "url must be"),
                           ("file:///C:/x", "only https")):
            with self.subTest(url=url):
                self.refused({"url": url}, words)

    def test_a_room_with_no_list_walks_nothing(self):
        roomconfig.freeze(cfg(hosts=None))
        self.refused({"url": URL}, "has no walk list")

    def test_bad_steps_are_refused_by_name(self):
        for steps, words in (([{"op": "eval", "js": "1"}], "op must be one of"), ([{"op": "click"}], "needs sel"),
                             ([{"op": "click", "sel": "a", "x": 1}], "no key x"),
                             ([{"op": "scroll", "y": 1, "sel": "a"}], "exactly one of"), ([{"op": "wait"}], "exactly one of"),
                             ([{"op": "press", "key": "F12"}], "key must be one of"),
                             ([{"op": "read", "sel": "a", "what": "js"}], "what must be one of"),
                             ([{"op": "shot", "name": "..\\x"}], "name must be"), ([{"op": "wait", "ms": 60000}], "ms must be"),
                             ([{"op": "goto", "url": "https://evil.example/"}], "not on room"),
                             ([{"op": "type", "sel": "a", "text": "x" * 2001}], "at most 2000"),
                             ([{"op": "wait", "ms": 1}] * 101, "at most 100"), ([{"op": "shot", "name": "s"}] * 21, "at most 20 shots"),
                             ("click", "steps must be a list")):
            with self.subTest(words=words):
                self.refused({"url": URL, "steps": steps}, words)

    def test_the_step_cap_is_100_caller_steps_and_the_tool_says_so(self):
        # P23-66 (REV 598108): one full Osprey response is 89 caller steps; 100 runs, 101 is refused (above).
        self.assertEqual(self.run_walk({"url": URL, "steps": [{"op": "wait", "ms": 1}] * 100})["ok"], True)
        self.assertEqual(len(self.runner.calls[0]["spec"]["steps"]), 100)
        self.assertIn("at most 120 s, 100 steps, 20 shots", mcp.Room.TOOLS["walk"]["description"])

    def test_one_walk_per_room_at_a_time(self):
        started, release = threading.Event(), threading.Event()

        def slow(argv, timeout, **kw):
            started.set()
            release.wait(10)
            return 0, "{}", ""
        t = threading.Thread(target=walk.run, args=("cxe1", {"url": URL}), kwargs={"runner": slow})
        t.start()
        self.assertTrue(started.wait(10))
        try:
            self.refused({"url": URL}, "already running")
        finally:
            release.set()
            t.join(10)
        self.assertEqual(self.run_walk({"url": URL})["ok"], True, "the lock is released after the walk")

    def test_a_timeout_or_no_result_is_named_and_the_profile_is_gone(self):
        seen = []

        def timeout(argv, timeout, *, data, **kw):
            profile = pathlib.Path(json.loads(data)["profile"])
            profile.mkdir(parents=True)
            seen.append(profile)
            raise subprocess.TimeoutExpired(argv, timeout)
        with self.assertRaises(walk.WalkError) as e:
            walk.run("cxe1", {"url": URL}, runner=timeout)
        self.assertIn("job, Chrome included, was ended", str(e.exception))
        self.assertFalse(seen[0].exists(), "a runner that died leaves no profile")
        with self.assertRaises(walk.WalkError) as e:
            walk.run("cxe1", {"url": URL}, runner=lambda argv, timeout, **kw: (1, "", "boom"))
        self.assertIn("no result (exit 1): boom", str(e.exception))


class Config(unittest.TestCase):
    BASE = '[chairs.c1]\nvendor = "claude"\n'

    def test_walk_hosts_parse_per_room(self):
        got = roomconfig.parse(self.BASE + '[walk.hosts]\nwebsite = ["example.com"]\n')
        self.assertEqual(got.walk_hosts, {"website": ("example.com",)})
        self.assertEqual(roomconfig.parse(self.BASE).walk_hosts, {})

    def test_anything_but_an_exact_lowercase_host_name_is_refused(self):
        for hosts in ('["1.2.3.4"]', '["*.example.com"]', '["Example.com"]', '["example.com:443"]', '["localhost"]',
                      '["https://example.com"]', '"example.com"'):
            with self.subTest(hosts=hosts), self.assertRaises(roomconfig.RoomConfigError):
                roomconfig.parse(self.BASE + f"[walk.hosts]\nwebsite = {hosts}\n")
        with self.assertRaises(roomconfig.RoomConfigError) as e:
            roomconfig.parse(self.BASE + '[walk]\nports = [443]\n')
        self.assertIn("ports", str(e.exception))

    def test_the_shipped_room_toml_lists_no_walk_hosts(self):
        """P49-15: the release carries no host; a room's walk hosts are the machine owner's own."""
        self.assertEqual(roomconfig.load(config.REPO / "room" / "room.toml").walk_hosts, {})


class Browser(unittest.TestCase):
    """mcp._walk: Browser is checked in the daemon, for any vendor's caller, and every walk is a room event."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(Store(), self.log, "T_arc")
        ref = types.SimpleNamespace(generation=3, session_id="s3", stopping=False, booting=False)
        self.room.occupancy = types.SimpleNamespace(ref=lambda chair: ref)
        self.who = occupancy.Principal("cxe1", 3)
        self.runs = []
        patcher = mock.patch.object(walk, "run", lambda chair, a: self.runs.append((chair, a)) or {"ok": True, "shots": ["p"]})
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, permissions):
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(cfg(permissions=permissions)))
        return mcp.handle(self.room, self.who, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                "params": {"name": "walk", "arguments": {"url": URL}}})["result"]

    def walk_events(self):
        return [e["meta"] for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "walk"]

    def test_browser_off_refuses_by_name_and_runs_nothing(self):
        r = self.call(permissions=())
        self.assertTrue(r["isError"])
        self.assertIn("walk needs Browser", r["content"][0]["text"])
        self.assertEqual(self.runs, [])
        self.assertEqual([m["result"] for m in self.walk_events()], ["refused"])

    def test_browser_on_runs_the_walk_and_records_it(self):
        r = self.call(permissions=("browser",))
        self.assertFalse(r["isError"], r)
        self.assertEqual(self.runs, [("cxe1", {"url": URL})])
        (event,) = self.walk_events()
        self.assertEqual((event["result"], event["shots"], event["url"]), ("done", 1, URL))

    def test_a_bare_chair_is_not_a_verified_occupant(self):
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(cfg()))
        r = mcp.handle(self.room, "cxe1", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "walk", "arguments": {"url": URL}}})["result"]
        self.assertIn("verified current occupant", r["content"][0]["text"])
        self.assertEqual(self.runs, [])


if __name__ == "__main__":
    unittest.main()
