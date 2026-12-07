"""Wake a Claude Code guest (orch#106, guest_contract §4): one fixed line into its Remote Control session.

    python -m room.claude_knock <session uuid>

The short-lived helper the guest wake runs (guests.py `_knock`), so the daemon never holds the owner's claude.ai token (revw 580981).
Ported from claude-hooks remote_knock.py v0.4, not imported (Coding_Harness_Canon 2.2). It finds the session at knock time and
stores nothing:

    ~/.claude/sessions/<pid>.json   sessionId == <uuid>, its pid running with creation time == procStart  ->  bridgeSessionId
    POST https://api.anthropic.com/v1/code/sessions/cse_<id>/events   one type:"user" event carrying TEXT

There is no text, URL or header argument: TEXT is the only thing this token can type into a live session. A redirect is refused,
so the bearer header never follows a 3xx. The exit code is the whole answer and the room names it from REASONS, so no response
body, exception text or token reaches the room's log; stdout carries only that fixed reason, for a person running it by hand.
No retry here: the room retries, and each retry runs this again, re-resolving the process and its bridge. Remote Control's
send is an undocumented internal API (v0.4 read it out of Claude Code), so a change there shows up as exit 7.
"""
import json
import pathlib
import re
import sys
import urllib.error
import urllib.request
import uuid

HOME = pathlib.Path.home()
SESSIONS = HOME / ".claude" / "sessions"
CREDENTIALS = HOME / ".claude" / ".credentials.json"
ACCOUNT = HOME / ".claude.json"
API = "https://api.anthropic.com"
BETA = "ccr-byoc-2025-07-29"
TEXT = "Room mail is waiting for you. Call the room's checkin tool, then inbox."
HTTP_TIMEOUT_S = 10
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
BRIDGE_RE = re.compile(r"session_[A-Za-z0-9]+")
REASONS = {
    0: "knocked: HTTP 200",
    2: "bad arguments: one lowercase session UUID",
    3: "no running Claude Code session with that id (no registry record, or its process is gone or its pid reused)",
    4: "the session has no Remote Control connection (no bridgeSessionId)",
    5: "the claude.ai credential or org id is missing or unreadable",
    6: "HTTP 401: the claude.ai token was rejected, likely expired",
    7: "the Remote Control send was refused (a non-200 status)",
    8: "network failure",
    9: "unexpected error in the knock helper",
    10: "a redirect was refused; the token is never sent on",
}


class Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _process_started(pid):
    """The creation time of a RUNNING process as a Windows FILETIME integer, or None. Never `os.kill(pid, 0)`, which on Windows
    terminates the process: this opens it read-only, checks it has not exited (STILL_ACTIVE, 259) and reads its creation time,
    the same FILETIME the registry's procStart holds."""
    if not isinstance(pid, int) or pid <= 0 or sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class _FT(ctypes.Structure):
        _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    handle = k32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
            return None
        created, exited, kernel, user = _FT(), _FT(), _FT(), _FT()
        if not k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return (created.hi << 32) | created.lo
    finally:
        k32.CloseHandle(handle)


def _alive(rec):
    try:
        return _process_started(rec.get("pid")) == int(rec.get("procStart"))
    except (TypeError, ValueError):
        return False


def _bridge_for(session):
    """The bridgeSessionId of the newest registry record for this session whose process is proven running. A record a dead or
    replaced process left behind is never an address."""
    recs = []
    for path in SESSIONS.glob("*.json"):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("sessionId") == session and _alive(rec):
            recs.append(rec)
    if not recs:
        raise Refused(3)
    newest = max(recs, key=lambda r: r["updatedAt"] if isinstance(r.get("updatedAt"), (int, float)) else 0)
    bridge = newest.get("bridgeSessionId")
    if not isinstance(bridge, str) or not BRIDGE_RE.fullmatch(bridge):
        raise Refused(4)
    return bridge


def check(session, pid, proc_start):
    """-> None when pid's registry record is exactly this session, started at proc_start, its process is running and it has a
    Remote Control bridge; else the REASONS code (3 no matching live record, 4 no bridge). File reads and one process check only:
    no credential, no send. The guest wake's arming test, so a wake that could not knock is refused when it is set."""
    try:
        rec = json.loads((SESSIONS / f"{pid}.json").read_text(encoding="utf-8")) if isinstance(pid, int) and pid > 0 else None
        ok = isinstance(rec, dict) and rec.get("sessionId") == session and rec.get("pid") == pid \
            and int(rec.get("procStart")) == proc_start and _alive(rec)
    except (OSError, ValueError, TypeError):
        return 3
    if not ok:
        return 3
    return None if isinstance(rec.get("bridgeSessionId"), str) and BRIDGE_RE.fullmatch(rec["bridgeSessionId"]) else 4


def _auth():
    try:
        token = json.loads(CREDENTIALS.read_text(encoding="utf-8"))["claudeAiOauth"]["accessToken"]
        org = json.loads(ACCOUNT.read_text(encoding="utf-8"))["oauthAccount"]["organizationUuid"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused(5) from None
    if not (isinstance(token, str) and token and isinstance(org, str) and org):
        raise Refused(5)
    return token, org


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None                                         # urllib then raises HTTPError with the 3xx code


def _opener():
    return urllib.request.build_opener(_NoRedirect)


def _post(bridge, token, org):
    body = {"events": [{"payload": {"type": "user", "message": {"role": "user", "content": TEXT},
                                    "parent_tool_use_id": None, "session_id": bridge, "uuid": str(uuid.uuid4())}}]}
    req = urllib.request.Request(
        f"{API}/v1/code/sessions/cse_{bridge[len('session_'):]}/events", data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json", "anthropic-beta": BETA,
                 "anthropic-version": "2023-06-01", "x-organization-uuid": org, "User-Agent": "tsar-claude-knock/1"})
    try:
        with _opener().open(req, timeout=HTTP_TIMEOUT_S) as resp:
            status = resp.status
    except urllib.error.HTTPError as e:
        raise Refused(6 if e.code == 401 else 10 if 300 <= e.code < 400 else 7) from None
    except (urllib.error.URLError, OSError):
        raise Refused(8) from None
    if status != 200:
        raise Refused(7)


def main(argv):
    code = 2
    if len(argv) == 1 and UUID_RE.fullmatch(argv[0]):
        try:
            bridge = _bridge_for(argv[0])                   # first: no live session, no credential read
            _post(bridge, *_auth())
            code = 0
        except Refused as r:
            code = r.code
        except Exception:                                    # noqa: BLE001 — named by code only; its text may carry anything
            code = 9
    print(f"{code}: {REASONS[code]}")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
