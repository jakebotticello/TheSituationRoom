"""P36-15 (orch G77, revw 790138): the Steward room's resource watch, as one poller that tells the owner's phone and wakes no chair.

    Reading(key, value, threshold, text, below=False)    one measured number; `below` means a LOW value is the breach (free RAM)
    Check(name, run, every_s)                            run() -> [Reading]; a raise is a failed pass
    Watch(checks, log, store, arc, send)                 .pass_() runs the checks that are due; .probe(); .readings()

A check owns what it measures; the watch owns the alerting. engi3's disk check is another Check in the same list.

Per key: ONE alert when a reading crosses its threshold, then silence until it falls back under 90% of the threshold (a `below`
key: back over 110%) and crosses again. That state is in memory, so a restart while a key is high repeats one alert (accepted).
A crossing is one system event to jake (no chair is addressed, so nothing wakes) and one phone line, whose outcome is its own
event; a phone send is never retried. THREE failed passes of one check in a row send ONE "watch blind" alert, re-armed by a
good pass. The daemon being down means no watch.

PROBE: `probe()` sends one real alert from the first reading, tagged PROBE, at threshold 0. Only the Steward-gated tool's
explicit probe argument calls it; `pass_` and `readings` never do, and neither touches the episode state.

Memory check (D2): one Win32_Process snapshot. TSaR's working set is the sum of the processes it owns (`owned`): each process
whose command line carries a MARKER below, plus every descendant of one (conhost, MCP helpers, chair shells). Measure only: a
command-line match is fine here and is never a kill rule (Project Canon 0.5). Marker classes, each read off the live process list
on 10-30: the room daemons and the switchboard host (`-m room`, which also matches `-m room.host` and `-m room.testrun`), the
frame (`-m frame`), chair claude.exe (`-n <NAME>-cc.gNN.<room>`; the owner's own claude carries no such name), Codex chairs'
app-servers (`codex-room`), and anything under this repo, the room home or a worktree (shims, the push broker, test Chromes with
their profile under _scratch). The owner's own Chrome, Brave and apps match none of them. A marker is a convention, not a proof. Not
counted: a browser with no marker of its own, even under a chair; the launch.pyw launchers; the Codex desktop
app; an unmarked process whose parent has exited. Those still appear in the top-5 of ALL processes.
"""
import json
import re
import time
from collections import defaultdict, namedtuple

from . import chrome_sweep, config, db, shim, telegram

EVENT, PHONE_EVENT, PROBE = "mem_watch", "mem_watch_phone", "PROBE"
REARM = 0.9                     # a key re-arms once it is back under this share of its threshold (over 1/REARM for a `below` key)
BLIND_AFTER = 3                 # failed passes of one check in a row
TOP = 5
SAMPLE_MAX = 40                 # readings one check's cached sample keeps (a disk check yields one per drive)
MARKERS = ("-m room", "-m frame", "codex-room", "\\tsar\\rooms\\", "harness\\tsar\\", "\\_scratch\\",
           "\\tsar\\frame\\webview")      # the last is the frame's WebView2 profile (LOCALAPPDATA\tsar\frame); matched on the lowered command line
CHAIR = re.compile(r"\s-n \S+-cc\.g\d+\.", re.I)
BROWSERS = ("chrome.exe", "brave.exe", "firefox.exe", "msedge.exe")     # never inherit: the owner's browser stays out even if a chair opens it
PHONE_SAID = {"sent": "the phone line was sent", "failed": "the phone line send failed ({why}); delivery is not confirmed either way",
              "unpaired": "no phone is paired, so no phone line was sent",
              "unconfirmed": "the phone line is UNCONFIRMED: it may have been sent"}
_CIM = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine,WorkingSetSize,"
        "@{n='Created';e={$_.CreationDate.ToFileTimeUtc()}} | ConvertTo-Json -Compress")

Reading = namedtuple("Reading", "key value threshold text below", defaults=(False,))
Check = namedtuple("Check", "name run every_s pick", defaults=(None,))      # pick(readings) -> the one a probe is built from


def gb(n):
    return f"{n / 2**30:.1f} GB"


def is_tsar(cmd):
    low = (cmd or "").lower()
    return any(m in low for m in MARKERS) or bool(CHAIR.search(cmd or ""))


def owned(rows):
    """-> the pids TSaR owns: every marked process (`is_tsar`) and every descendant of one. A child inherits only if both creation
    times are known and it is not older than its parent: Windows keeps a dead parent's pid on the child, and reuses pids."""
    kids = defaultdict(list)
    for r in rows:
        kids[r["ppid"]].append(r)
    todo = [r for r in rows if is_tsar(r["cmd"])]
    mine = {r["pid"] for r in todo}
    while todo:
        top = todo.pop()
        for kid in kids[top["pid"]]:
            if (kid["pid"] not in mine and kid["name"].lower() not in BROWSERS
                    and None not in (top["created"], kid["created"]) and kid["created"] >= top["created"]):
                mine.add(kid["pid"])
                todo.append(kid)
    return mine


def processes():
    """-> [{"pid", "ppid", "name", "cmd", "ws", "created"}] from one CIM read; `created` is a FILETIME or None; a row without a
    readable working set is dropped."""
    out = chrome_sweep._ps(_CIM)
    rows = json.loads(out) if out else []
    return [{"pid": r["ProcessId"], "ppid": r.get("ParentProcessId"), "name": r.get("Name") or "?", "cmd": r.get("CommandLine"),
             "ws": int(r["WorkingSetSize"]), "created": r.get("Created")}
            for r in ([rows] if isinstance(rows, dict) else rows) if isinstance(r.get("WorkingSetSize"), int)]


def memory_check(procs=processes, free=shim.free_ram, limits=lambda: (config.WATCH_WORKING_SET_BYTES, config.WATCH_FREE_BYTES)):
    """The Check body for D2: [TSaR working set, machine free RAM], each naming the top 5 consumers across ALL processes."""
    def run():
        rows, ceiling, floor = procs(), *limits()
        mine = owned(rows)
        total = sum(r["ws"] for r in rows if r["pid"] in mine)
        top = ", ".join(f"{r['name']} {gb(r['ws'])} (pid {r['pid']}{'' if r['pid'] in mine else ', not TSaR'})"
                        for r in sorted(rows, key=lambda r: -r["ws"])[:TOP])
        left = free()
        return [Reading("tsar_ws", total, ceiling, f"TSaR working set {gb(total)} (limit {gb(ceiling)}). Top {TOP}: {top}"),
                Reading("free_ram", left, floor, f"Machine free RAM {gb(left)} (floor {gb(floor)}). Top {TOP}: {top}", below=True)]
    return run


class Watch:
    def __init__(self, checks, log, store, arc, send, clock=time.monotonic, wall=time.time):
        """checks: [Check]; send(text, ref) is the phone send. Every effect is injected."""
        self.checks, self.log, self.store, self.arc, self.send, self.clock = checks, log, store, arc, send, clock
        self.wall = wall
        self.due = {c.name: 0.0 for c in checks}        # check -> the monotonic time it next runs
        self.active = set()                             # keys alerted and not yet re-armed
        self.failed = {}                                # check -> consecutive failed passes
        self.blind = set()                              # checks whose blind alert is out
        self.last = {}                                  # check -> {at, result}: its last scheduled pass, the freshness receipt
        self.samples = {}                               # check -> {at, status, readings}: the last scheduled pass's numbers (sampled(), P38)

    def sampled(self):
        """-> {check: {at, status, readings[, failed_at]}}: what the SCHEDULED passes measured, copied, for the cockpit's top bar. Nothing runs
        here and nothing is sent. A failed pass keeps the last good readings and their `at`, with status "failed" and its own failed_at."""
        return {name: {**s, "readings": [dict(r) for r in s["readings"]]} for name, s in self.samples.items()}

    def _sample(self, name, got):
        """Cache one pass's readings: key, value, threshold and `below` only, never the text (it names the top processes). None: it failed."""
        at = int(self.wall())
        if got is None:
            old = self.samples.get(name)
            self.samples[name] = {**old, "status": "failed", "failed_at": at} if old else {"at": None, "status": "failed", "failed_at": at, "readings": []}
            return
        self.samples[name] = {"at": at, "status": "ok", "readings": [
            {"key": r.key, "value": r.value, "threshold": r.threshold, "below": bool(r.below)} for r in got[:SAMPLE_MAX]]}

    def pass_(self):
        """Run each due check once. A failure is counted and named by raising after the other checks have run."""
        errors = []
        for c in self.checks:
            now = self.clock()
            if now < self.due[c.name]:
                continue
            self.due[c.name] = now + c.every_s
            try:
                got = c.run()
            except Exception as e:  # noqa: BLE001 — counted below, then named
                self.failed[c.name] = self.failed.get(c.name, 0) + 1
                if self.failed[c.name] >= BLIND_AFTER and c.name not in self.blind:
                    self.blind.add(c.name)
                    self._alert(f"blind:{c.name}", f"watch blind: the {c.name} check failed {BLIND_AFTER} passes in a row "
                                                   f"({type(e).__name__}: {telegram.scrub(e)}); it is not watching", {})
                self.last[c.name] = {"at": int(self.wall()), "result": f"failed: {type(e).__name__}: {e}"}
                self._sample(c.name, None)
                errors.append(f"{c.name}: {type(e).__name__}: {e}")
                continue
            self.last[c.name] = {"at": int(self.wall()), "result": "ok"}
            self._sample(c.name, got)
            self.failed.pop(c.name, None)
            self.blind.discard(c.name)
            for r in got:
                self._cross(r)
        if errors:
            raise RuntimeError("; ".join(errors))

    def _cross(self, r):
        edge = r.threshold / REARM if r.below else r.threshold * REARM
        over = r.value < r.threshold if r.below else r.value >= r.threshold
        back = r.value > edge if r.below else r.value < edge
        if over and r.key not in self.active:
            self.active.add(r.key)
            self._alert(r.key, r.text, {"value": r.value, "threshold": r.threshold})
        elif back:
            self.active.discard(r.key)

    def readings(self):
        """Every check's readings now, nothing sent and no state changed. -> {check: [{key, value, threshold, text}]}."""
        return {c.name: [r._asdict() for r in c.run()] for c in self.checks}

    def probe(self, check=None):
        """One real alert, tagged PROBE, from the named check (the first by default): its `pick` reading, else its first.
        An unknown name is a ValueError before anything runs or is sent. Crossing and episode state are not touched.
        -> the reading it was built from."""
        c = self.checks[0] if check is None else next((c for c in self.checks if c.name == check), None)
        if c is None:
            raise ValueError(f"no check named {check!r}; the checks are {', '.join(c.name for c in self.checks)}")
        got = c.run()
        r = (c.pick or (lambda rs: rs[0]))(got)
        self._alert("probe", f"{PROBE}: {r.text}", {"value": r.value, "threshold": 0})
        return r._asdict()

    def _alert(self, key, text, extra):
        ev = db.record(self.log, self.store, frm="room", to=["jake"], kind="system", arc=self.arc, body=text,
                       meta={"event": EVENT, "key": key, **extra})
        why = ""
        try:
            self.send(text, ev["id"])
            outcome = "sent"
        except telegram.TelegramUnpaired:
            outcome = "unpaired"
        except telegram.TelegramUnconfirmed:
            outcome = "unconfirmed"
        except Exception as e:  # noqa: BLE001 — a TelegramError or an OSError: failed, and said
            outcome, why = "failed", telegram.scrub(f"{type(e).__name__}: {e}")
        db.record(self.log, self.store, frm="room", to=["jake"], kind="system", arc=self.arc,
                  body=f"{key}: " + PHONE_SAID[outcome].format(why=why),
                  meta={"event": PHONE_EVENT, "key": key, "outcome": outcome})
