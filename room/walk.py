"""The mobile walk (walk390: orch 594502, REV 594465/594486, plan r3 b09c5c4c): a chair loads a page of its own room's site
in a headless Chrome at a true phone viewport, runs a short list of steps and gets each step's result back. Not the Phase
walk (roomconfig.walk), which is a denominator of chairs.

    walk.run(chair, args) -> the runner's result: {ok, final_url, viewport, steps, shots, console, refusals, error}

This module checks the request and composes the runner's spec; web/tools/walk.mjs does the browser work inside a kill-on-close
job (shim.run_in_job), so a timeout or the daemon's own death ends its Chrome with it. The fence:
  · the url and every goto are https, default port, on a host in room.toml [walk.hosts] <room id>, exactly; a room with no
    list walks nothing;
  · the runner's proxy refuses every proxied browser request to a non-public address (walk_proxy.mjs); public hosts are open,
    so a third-party script the page loads runs and reaches what it reaches;
  · the profile is fresh under <ROOM_HOME>/walk and deleted after; shots go to <project>/_scratch/walk/<chair>/.
The caller's Browser permission is mcp._walk's check, not this module's. One walk per room at a time.
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.parse

from . import config, roomconfig, shim

RUNNER = config.REPO / "web" / "tools" / "walk.mjs"
TIMEOUT_S, DEADLINE_MS = 120, 110_000       # the job's hard ceiling, and the runner's own, inside it
# MAX_STEPS counts the caller's steps; the runner adds one goto to the url first. 100 holds one full site-review response with
# every optional section and its shots and reads (89 caller steps) plus 11 to spare.
MAX_STEPS, MAX_SHOTS, MAX_SEL, MAX_TEXT, MAX_WAIT_MS = 100, 20, 500, 2000, 10_000
READ_BYTES, TOTAL_READ_BYTES = 8192, 32768
DEVICES = {"iphone": {"width": 390, "height": 844, "dpr": 3,
                      "ua": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
                            "Version/17.5 Mobile/15E148 Safari/604.1"}}
KEYS = ("Enter", "Tab", "Escape", "Backspace", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight")
READS = ("text", "html", "box")
# op -> (required keys, optional keys). scroll and wait take exactly one of theirs.
STEPS = {"goto": ({"url"}, set()), "click": ({"sel"}, set()), "type": ({"sel", "text"}, set()), "press": ({"key"}, set()),
         "scroll": (set(), {"y", "sel"}), "wait": (set(), {"ms", "sel"}), "read": ({"sel"}, {"what"}),
         "shot": ({"name"}, {"full"})}
SHOT_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")
# The runner and its Chrome see only these variables, copied when present: no room token, no vendor credential.
ENV_ALLOW = frozenset({"COMSPEC", "LOCALAPPDATA", "PATH", "PATHEXT", "PROGRAMFILES", "PROGRAMFILES(X86)", "SYSTEMDRIVE",
                       "SYSTEMROOT", "TEMP", "TMP", "USERPROFILE"})
_busy = threading.Lock()


class WalkError(Exception):
    """A walk the room refuses, or one that could not run. The message is what the caller reads."""


def hosts(room=None):
    return roomconfig.current().walk_hosts.get(room or config.PROJECT, ())


def check_url(url, allowed):
    if not isinstance(url, str) or not url or len(url) > 2048:
        raise WalkError("url must be a string of at most 2048 characters")
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https":
        raise WalkError(f"{url}: only https is walked")
    if u.username is not None or u.password is not None or u.port not in (None, 443):
        raise WalkError(f"{url}: no user info and no port but 443")
    if u.hostname not in allowed:
        raise WalkError(f"{u.hostname} is not on room {config.PROJECT}'s walk list ({', '.join(allowed)})")


def _str(i, step, key, most):
    v = step[key]
    if not isinstance(v, str) or not v or len(v) > most:
        raise WalkError(f"step {i}: {key} must be a non-empty string of at most {most} characters")


def check_steps(steps, allowed):
    if not isinstance(steps, list) or len(steps) > MAX_STEPS:
        raise WalkError(f"steps must be a list of at most {MAX_STEPS}")
    if sum(isinstance(s, dict) and s.get("op") == "shot" for s in steps) > MAX_SHOTS:
        raise WalkError(f"at most {MAX_SHOTS} shots a walk")
    for i, step in enumerate(steps):
        if not isinstance(step, dict) or step.get("op") not in STEPS:
            raise WalkError(f"step {i}: op must be one of {', '.join(STEPS)}")
        need, may = STEPS[step["op"]]
        keys = set(step) - {"op"}
        if keys - need - may:
            raise WalkError(f"step {i} ({step['op']}): no key {', '.join(sorted(keys - need - may))}")
        if need - keys:
            raise WalkError(f"step {i} ({step['op']}): needs {', '.join(sorted(need - keys))}")
        if step["op"] in ("scroll", "wait") and len(keys & may) != 1:
            raise WalkError(f"step {i} ({step['op']}): exactly one of {', '.join(sorted(may))}")
        if "sel" in step:
            _str(i, step, "sel", MAX_SEL)
        if "text" in step:
            _str(i, step, "text", MAX_TEXT)
        if "url" in step:
            check_url(step["url"], allowed)
        if "key" in step and step["key"] not in KEYS:
            raise WalkError(f"step {i}: key must be one of {', '.join(KEYS)}")
        if "what" in step and step["what"] not in READS:
            raise WalkError(f"step {i}: what must be one of {', '.join(READS)}")
        if "y" in step and (type(step["y"]) is not int or step["y"] < 0):
            raise WalkError(f"step {i}: y must be a whole number of pixels, 0 or more")
        if "ms" in step and (type(step["ms"]) is not int or not 0 <= step["ms"] <= MAX_WAIT_MS):
            raise WalkError(f"step {i}: ms must be a whole number, 0 to {MAX_WAIT_MS}")
        if "name" in step and not (isinstance(step["name"], str) and SHOT_NAME.fullmatch(step["name"])):
            raise WalkError(f"step {i}: name must be 1-40 letters, digits, _ or -")
        if "full" in step and type(step["full"]) is not bool:
            raise WalkError(f"step {i}: full must be true or false")


def run(chair, args, runner=shim.run_in_job):
    """Check `args` ({url, steps?, device?}), run the walk and return its result. `runner` is the test seam."""
    allowed = hosts()
    if not allowed:
        raise WalkError(f"room {config.PROJECT} has no walk list ([walk.hosts] in room.toml), so it walks nothing")
    url, steps, device = args.get("url"), args.get("steps", []), args.get("device", "iphone")
    check_url(url, allowed)
    check_steps(steps, allowed)
    if device not in DEVICES:
        raise WalkError(f"device must be one of {', '.join(DEVICES)}")
    node = shutil.which("node")
    if node is None:
        raise WalkError("node is not on the daemon's PATH, so the walk runner cannot start")
    if not _busy.acquire(blocking=False):
        raise WalkError("a walk is already running in this room; call again when it ends")
    try:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        profile = config.ROOM_HOME / "walk" / f"{stamp}-{secrets.token_hex(3)}"
        spec = {"url": url, "steps": steps, "device": DEVICES[device], "hosts": list(allowed), "profile": str(profile),
                "out_dir": str(config.SCRATCH / "walk" / chair), "stamp": stamp, "deadline_ms": DEADLINE_MS,
                "read_bytes": READ_BYTES, "total_read_bytes": TOTAL_READ_BYTES}
        env = {k: v for k, v in os.environ.items() if k.upper() in ENV_ALLOW}
        try:
            rc, out, err = runner([node, str(RUNNER)], TIMEOUT_S, env=env, data=json.dumps(spec).encode("utf-8"),
                                  what="the walk runner")
        except subprocess.TimeoutExpired:
            raise WalkError(f"the walk ran past {TIMEOUT_S} s and its job, Chrome included, was ended") from None
        except OSError as e:
            raise WalkError(f"the walk runner did not start: {e}") from None
        finally:
            shutil.rmtree(profile, ignore_errors=True)          # the runner deletes it; this covers a runner that died
        try:
            result = json.loads(out)
        except ValueError:
            raise WalkError(f"the walk runner returned no result (exit {rc}): {err.strip()[-500:]}") from None
        if not isinstance(result, dict):
            raise WalkError(f"the walk runner returned {type(result).__name__}, not a result")
        return result
    finally:
        _busy.release()
