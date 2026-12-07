"""The native mail mod's control channel, room side (P18-13 S3, REV 205691): files, never the network.

The mod must not call the room over HTTP: `$.http.fetch` takes no timeout and no signal, and a room that accepts and never
answers stalled the host's next turn about 30 s (eng_cc2 184014, 184132). So the mod talks the way the receipt spool does:

    request   <chair dir>/native_ctl/req-<nonce32>-<seq8>.json    {"nonce", "seq", "generation", "op", "body"}
    response  <chair dir>/native_ctl/resp-<nonce32>-<seq8>.json   {"ok": true, "result": {...}} | {"ok": false, "error": "..."}

The nonce is one per mod load, so a name is never reused and no file is rewritten. The mod sends ONE request at a time and
reads the response of the request it sent; it can't remove a file ($.fs has no remove), so the room does:

  · a request is answered once. The response is written to a temp name and renamed into place, so the mod never reads a
    torn one, and the request is deleted only after. A request whose response is already on disk (a crash between the two)
    is NOT handled again: its file is just removed.
  · a response is kept while it may still be read: all but the newest of a nonce go at once, and the newest goes when it is
    RESP_KEEP_S old (its mod load is gone).
  · a request that is oversize, parses as nothing, names an unknown op, or carries a generation that is not its
    directory's is answered with a refusal that names why, so the mod never waits on a file that will not be answered. A
    torn one is first left (its writer may be finishing it) and refused once it is RESP_KEEP_S old.

Only the CURRENT generation's directory is served: a predecessor's requests are stale by definition. Said plainly: a daemon
that dies between the handler and the response write handles the same request again on the next boot, and the handler's own
idempotence (S2's claim) is what makes that safe; the mod never resubmits on the strength of a missing response.
"""
import json
import os
import re
import time

from .writes import RoomError

DIR = "native_ctl"
OPS = ("status", "hello", "claim", "receipt", "bound", "settled")
REQ = re.compile(r"^req-([0-9a-f]{32})-(\d{8})\.json$")
RESP = re.compile(r"^resp-([0-9a-f]{32})-(\d{8})\.json$")
REQ_MAX = 64 * 1024
PER_PASS = 20
RESP_KEEP_S = 120
GEN = re.compile(r"^g(\d+)$")


def _gen_of(path):
    m = GEN.match(os.path.basename(os.path.normpath(path)))
    return int(m.group(1)) if m else None


def _write(path, doc):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    os.replace(tmp, path)


class Control:
    def __init__(self, handle, clock=time.time):
        """`handle(op, chair, generation, body) -> dict`, raising RoomError for a refusal (room/native.py)."""
        self.handle, self.clock = handle, clock

    def _outcome(self, doc, name, chair, generation):
        if not isinstance(doc, dict) or doc.get("op") not in OPS or not isinstance(doc.get("body"), dict):
            return {"ok": False, "error": f"{name}: not a native request (op one of {', '.join(OPS)}, body an object)"}
        if doc.get("generation") != generation:
            return {"ok": False, "error": f"{name}: the file says generation {doc.get('generation')!r}, its directory is {generation!r}"}
        try:
            return {"ok": True, "result": self.handle(doc["op"], chair, generation, doc["body"])}
        except RoomError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:                       # noqa: BLE001 - the mod gets a named failure, never silence
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def _answer(self, root, name, chair, generation):
        """One request file. -> "answered", "removed" (it had been answered already, or is gone) or "bad" (left)."""
        req, resp = os.path.join(root, name), os.path.join(root, "resp-" + name[len("req-"):])
        if os.path.exists(resp):                     # answered before a crash took the delete: never handled twice
            os.remove(req)
            return "removed"
        try:
            st = os.stat(req)
        except FileNotFoundError:
            return "removed"
        out = None
        if st.st_size > REQ_MAX:
            out = {"ok": False, "error": f"{name}: over {REQ_MAX} bytes"}
        else:
            try:
                with open(req, "rb") as fh:
                    doc = json.loads(fh.read())
            except (OSError, ValueError, RecursionError):
                if self.clock() - st.st_mtime < RESP_KEEP_S:
                    return "bad"                     # torn for now: its writer may be finishing it
                out = {"ok": False, "error": f"{name}: unreadable for {RESP_KEEP_S}s, refused"}
        _write(resp, out or self._outcome(doc, name, chair, generation))
        os.remove(req)
        return "answered"

    def _tidy(self, root, names):
        newest = {}
        for n in names:
            m = RESP.match(n)
            if m:
                newest[m[1]] = max(newest.get(m[1], ""), n)
        for n in names:
            m = RESP.match(n)
            if not m:
                continue
            try:
                if n != newest[m[1]] or self.clock() - os.stat(os.path.join(root, n)).st_mtime > RESP_KEEP_S:
                    os.remove(os.path.join(root, n))
            except OSError:
                pass

    def scan(self, chair, generation, chair_dir):
        """One pass over one chair's control dir. -> {"answered", "bad", "left", "state"}; state missing | ok | unknown."""
        out = {"answered": 0, "bad": 0, "left": 0, "state": "ok"}
        root = os.path.join(chair_dir, DIR)
        try:
            with os.scandir(root) as it:
                names = sorted(e.name for e in it if e.is_file())
        except (FileNotFoundError, NotADirectoryError):
            out["state"] = "missing"
            return out
        except OSError:
            out["state"] = "unknown"
            return out
        for i, name in enumerate(n for n in names if REQ.match(n)):
            if i >= PER_PASS:
                out["left"] += 1
                continue
            try:
                got = self._answer(root, name, chair, generation)
            except OSError:
                got = "bad"                          # a failed write or delete: the file stays, tried again next pass
            if got in ("answered", "bad"):
                out[got] += 1
        self._tidy(root, names)
        return out


def run_pass(control, handles, mods_of):
    """Serve every mod-on chair's current control dir. `handles`: chair -> runtime handle (a dict with `dir`; a Codex
    chair's is not one and is skipped). Each chair is its own try. -> {"errors": [...]}, what the caller names."""
    out = {"errors": []}
    for chair, h in sorted(handles.items()):
        if not isinstance(h, dict) or not h.get("dir") or not mods_of(chair):
            continue
        try:
            got = control.scan(chair, _gen_of(h["dir"]), h["dir"])
            if got["state"] == "unknown":
                out["errors"].append(f"{chair}: the native control dir could not be listed")
            if got["bad"]:
                out["errors"].append(f"{chair}: {got['bad']} native request(s) unreadable")
        except Exception as e:                       # noqa: BLE001 - named; the next chair still runs
            out["errors"].append(f"{chair}: {type(e).__name__}: {e}")
    return out
