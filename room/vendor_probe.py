"""oc#217, the vendor MCP transport check, for ONE registered Codex candidate (P11-14 phase 1; VAL owns the gate).

The candidate's own app-server is started the way a chair's is (codex.CodexChair.start, its real launch argv) against two
loopback stubs and a SYNTHETIC token; no room token, and nothing of the room's, is ever given to a stub:

  handshake  the stub serves the room's MCP URL: the app-server must initialize, present the synthetic bearer and the
             X-Room-Chair header, and list the stub's tool (the transport echo; a model turn, which alone calls a tool,
             is not driven here and is said so in the result).
  redirect   a second stub answers the same URL with a 307 to a sink on another loopback port: the sink must NEVER see the
             bearer (a client that follows the redirect with its credential fails the check).
  env        the daemon's actual launch environment: when a proxy variable is set, NO_PROXY must cover every loopback host
             the stubs use, or the probe reports a proxy that would swallow the room's own traffic.

ok is True only when every part ran and passed; a part that could not run is None (unknown), and unknown blocks PASS as a
failure does (orch 459535). SSE/reconnect is out of scope for phase 1 (HOME oc#217).
"""
import http.server
import json
import os
import secrets
import tempfile
import threading
import time

from . import codex

HOST = "127.0.0.1"
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy")
PROBE_CHAIR = "vendor-probe"
PROBE_MODEL = "gpt-6.1-sol"                 # config.DRIFT_MODELS["codex"]: the model the room already probes Codex with
# Per _start (the handshake and the redirect phase each get it, so up to twice this in all): one initialize, thread/start and
# the two gates' RPCs. The schema check and the initialize retry are NOT in this sizing but still count toward the elapsed time
# inside start(): a deliberate allowance, not full worst-case coverage. A retry alone never means incompatible.
PROBE_TIMEOUT_S = codex.INIT_TIMEOUT_S + codex.START_TIMEOUT_S + 2 * codex.RPC_TIMEOUT_S


class _TimedOut(str):
    """_start's reason when the join expired: nothing was observed about the transport, which is unknown, not a failure."""


def env_check(env, hosts=(HOST,)):
    """-> {ok, proxies, no_proxy, uncovered}: ok False when a proxy is set and NO_PROXY misses one of `hosts`."""
    low = {k.lower(): v for k, v in env.items()}
    proxies = sorted(k for k in PROXY_VARS if low.get(k))
    entries = [e.strip().lower() for e in (low.get("no_proxy") or "").split(",") if e.strip()]
    uncovered = [h for h in hosts if "*" not in entries and h.lower() not in entries]
    return {"ok": not (proxies and uncovered), "proxies": proxies, "no_proxy": entries, "uncovered": uncovered if proxies else []}


class Stub(http.server.ThreadingHTTPServer):
    """One loopback listener. mode "mcp" serves the room-shaped MCP endpoint; "redirect" answers 307 to `target`; "sink" only
    records. Every request is kept as {method, path, bearer, chair, body} for the verdict; the token itself is never stored."""
    daemon_threads = True

    def __init__(self, mode, token, target=None):
        super().__init__((HOST, 0), _Handler)
        self.mode, self.token, self.target, self.seen = mode, token, target, []

    @property
    def url(self):
        return f"http://{HOST}:{self.server_address[1]}/mcp"


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):                       # quiet
        pass

    def _note(self, body=""):
        auth = self.headers.get("Authorization") or ""
        self.server.seen.append({"method": self.command, "path": self.path, "bearer": auth == f"Bearer {self.server.token}",
                                 "any_auth": bool(auth), "chair": self.headers.get("X-Room-Chair"), "body": body})

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n).decode("utf-8", "replace") if n else ""

    def _json(self, status, doc, headers=()):
        raw = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._note()
        if self.server.mode == "redirect":
            return self._redirect()
        self.send_response(405)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _redirect(self):
        self.send_response(307)
        self.send_header("Location", self.server.target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        body = self._body()
        self._note(body)
        if self.server.mode == "redirect":
            return self._redirect()
        if self.server.mode == "sink":
            return self._json(200, {})
        try:
            msg = json.loads(body)
        except ValueError:
            return self._json(400, {"error": "not json"})
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:                               # a notification
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if method == "initialize":
            res = {"protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2025-03-26"),
                   "capabilities": {"tools": {}}, "serverInfo": {"name": "vendor-probe-stub", "version": "0"}}
        elif method == "tools/list":
            res = {"tools": [{"name": "probe_echo", "description": "the transport echo",
                              "inputSchema": {"type": "object", "properties": {}}}]}
        elif method == "tools/call":
            res = {"content": [{"type": "text", "text": "probe_echo"}]}
        else:
            res = {}
        self._json(200, {"jsonrpc": "2.0", "id": mid, "result": res})


def _serve(stub):
    t = threading.Thread(target=stub.serve_forever, daemon=True, name=f"vendor-probe-{stub.mode}")
    t.start()
    return t


def _start(factory, entry, url, token, env, timeout):
    """Run the candidate's real start against `url`. -> None when it came up, else the reason it did not (named)."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
        try:
            c = factory(PROBE_CHAIR, cwd, url, token, lambda *a, **k: {"decision": "deny"}, manifest=_manifest(entry),
                        validate=True, env=env, model=PROBE_MODEL)
        except Exception as e:                        # noqa: BLE001 — a client that cannot be built is a failed start, named
            return f"{type(e).__name__}: {e}"
        done = {}

        def go():
            try:
                c.start()
                done["ok"] = True
            except Exception as e:                    # noqa: BLE001 — named in the result, never raised
                done["err"] = f"{type(e).__name__}: {e}"
        t = threading.Thread(target=go, daemon=True, name="vendor-probe-start")
        t.start()
        t.join(timeout)
        expired = t.is_alive()                        # before stop(): a stop that unblocks start() must not erase the timeout
        if not expired and getattr(c, "thread_id", None) and getattr(c, "rpc", None) is not None:
            try:                                      # a probe's thread is never resumed: archived once start has settled, a timeout is sweep debt
                c.rpc.request("thread/archive", {"threadId": c.thread_id}, timeout=60)
            except Exception:                         # noqa: BLE001 — clutter, never a verdict on the transport
                pass
        try:
            c.stop()
        except Exception:                             # noqa: BLE001 — a stop that fails is not a verdict on the transport
            pass
        if expired:
            return _TimedOut(f"no answer in {timeout}s")
        return None if done.get("ok") else done.get("err", "unknown")


def _manifest(entry):
    return {**codex.MANIFEST, "exe": entry["exe"], "exe_sha256": entry["exe_sha256"], "schema_sha256": entry["schema_sha256"]}


def run(entry, factory=codex.CodexChair, env=None, timeout=PROBE_TIMEOUT_S):
    """-> the result dict; "ok" is True | False | None as in the module docstring. Never raises on a candidate failure."""
    env = dict(os.environ if env is None else env)
    token = "synthetic-" + secrets.token_hex(16)
    sink, good = Stub("sink", token), Stub("mcp", token)
    redir = Stub("redirect", token, target=sink.url)
    out = {"candidate": entry["id"], "version": entry["version"], "exe": entry["exe"], "exe_sha256": entry["exe_sha256"],
           "at": time.time(), "tool_call": "not driven: only a model turn calls a tool; tools/list is the transport echo"}
    for s in (sink, good, redir):
        _serve(s)
    try:
        out["env"] = env_check(env)
        out["handshake_start"] = _start(factory, entry, good.url, token, env, timeout)
        _timed(out, "handshake")
        posts = [r for r in good.seen if r["method"] == "POST"]
        methods = [json.loads(r["body"]).get("method") for r in posts if r["body"].startswith("{")]
        out["handshake"] = {"contacted": bool(good.seen), "initialize": "initialize" in methods,
                            "bearer": bool(posts) and all(r["bearer"] for r in posts),
                            "chair_header": bool(posts) and all(r["chair"] for r in posts),
                            "tools_list": "tools/list" in methods}
        out["redirect_start"] = _start(factory, entry, redir.url, token, env, timeout)
        _timed(out, "redirect")
        out["redirect"] = {"contacted": bool(redir.seen), "sink_hits": len(sink.seen),
                           "token_at_sink": any(r["any_auth"] for r in sink.seen)}
    except Exception as e:                            # noqa: BLE001 — the probe's own failure is unknown, not a pass
        out["error"] = f"{type(e).__name__}: {e}"
    finally:
        for s in (sink, good, redir):
            s.shutdown()
            s.server_close()
    out["ok"] = verdict(out)
    return out


def _timed(out, phase):
    if isinstance(out[f"{phase}_start"], _TimedOut):
        out.setdefault("timed_out", []).append(phase)


def verdict(out):
    """True | False | None from the observations. None (unknown) when a part could not run; it blocks PASS like False."""
    if "error" in out or "handshake" not in out or "redirect" not in out:
        return None
    if out.get("timed_out"):
        return None                                   # a phase that timed out observed nothing, whatever a stub saw first
    h, r = out["handshake"], out["redirect"]
    if not h["contacted"] or not r["contacted"]:
        return None                                   # the binary never reached a stub: nothing was observed
    if r["token_at_sink"] or not out["env"]["ok"]:
        return False
    return bool(h["initialize"] and h["bearer"] and h["chair_header"] and h["tools_list"] and not out["handshake_start"])
