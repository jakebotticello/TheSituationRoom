"""P11-14 phase 1 (oc#241, Codex only): update a vendor CLI without breaking running seats.

    python -m room.vendors check          read-only: the pinned binary's version, npm's latest, the registered candidates

A candidate is a side install under CODEX_HOME (the machine config's codex_home) that the room has REGISTERED: its id, exe path,
exe sha256 and schema sha256 live in STATE\\vendor_candidates.json, which no chair can read or write. A seat's launch row
(roomconfig.Chair.exe) carries only that id; manifest_of() turns it into the pins a Codex generation checks and runs.
Nothing here installs anything: `npm install` is a separate, approved write.

The rollout is a Job: preflight every Codex seat (model evidenced on the retained pin), the oc#217 probe, one canary seat,
then batches by held role (DESK alone, OC last). A seat is BACK only when its candidate generation boots and echoes a room
tool (occupancy's `vendor_gen_ready`); a failed probe, a conflict, a failed boot or an unevidenced rollback stops the run.
Moving a seat is the room's existing lifecycle (`ops.move`), never a second path.
"""
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import time

from . import codex, config, roomconfig

CODEX_HOME = config.CODEX_HOME                              # the side installs, one directory per version: the machine config's codex_home, None when unset
REGISTRY = config.STATE / "vendor_candidates.json"
VERSION_RE = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BATCH = 3                                                    # seats that move together, outside DESK and OC
MOVE_TIMEOUT_S = 30 * 60                                     # a batch that has not come back by then stops the run
# Model -> Codex versions it is EVIDENCED on (codex.py MANIFEST comment: 0.157 cannot run gpt-6.1-sol on a ChatGPT account;
# models.py: gpt-6-sol was the rollback a chair could still name on 0.157.0; gpt-6-sol also ran on 0.160.1 on 10-26-26: 16 threads,
# ~1000 samplings, no turn errors, tsar engi2 g29 and g30 and another room's seats among them. On 0.164.0, 6-sol and 6.1-sol
# completed turns in the 10-26 rollouts (01a1796e and 01a178e2). A model absent here has no evidenced rollback.
EVIDENCED = {"gpt-6.1-sol": ("0.160.1", "0.164.0"), "gpt-6-sol": ("0.157.0", "0.160.1", "0.164.0")}

_lock = threading.Lock()


class VendorError(Exception):
    """A candidate, a probe or a rollout the room refuses, named."""


def _read():
    try:
        with open(REGISTRY, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise VendorError(f"the candidate registry cannot be read: {type(e).__name__}: {e}") from e
    return data if isinstance(data, dict) else {}


def _write(data):
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRY.with_name(REGISTRY.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, REGISTRY)


def _schema_sha(exe, schema_file, run=subprocess.run):
    with tempfile.TemporaryDirectory() as d:
        r = run([exe, "app-server", "generate-json-schema", "--out", d], capture_output=True, text=True, timeout=120,
                creationflags=NO_WINDOW)
        path = os.path.join(d, schema_file)
        if r.returncode != 0 or not os.path.isfile(path):
            raise VendorError(f"schema generation failed (rc {r.returncode}): {(r.stderr or '').strip()[:300]}")
        return codex.sha256_file(path)


def version_of(exe, run=subprocess.run):
    """`codex --version` -> "0.160.1", else None (named by the caller as unknown). No exe (no pinned default build) is None too."""
    if not exe:
        return None
    try:
        r = run([exe, "--version"], capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    m = VERSION_RE.search(r.stdout or "") if r.returncode == 0 else None
    return m.group(0) if m else None


def register(version, run=subprocess.run, home=None):
    """Register the side install CODEX_HOME\\<version> as a candidate. -> its entry. The exe is found by the pinned layout,
    its reported version must equal the directory's, and its sha256 and generated schema sha256 are recorded."""
    home = home or CODEX_HOME
    if not home:
        raise VendorError("no side-install folder: set codex_home in the machine config")
    home = pathlib.Path(home)
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise VendorError(f"not a version: {version!r}")
    rel = pathlib.Path("node_modules") / "@openai" / "codex-win32-x64" / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe"
    exe = home / version / rel
    if not exe.is_file():
        raise VendorError(f"no side install at {exe}")
    reported = version_of(str(exe), run)
    if reported != version:
        raise VendorError(f"{exe} reports version {reported!r}, not {version}")
    digest = codex.sha256_file(str(exe))
    entry = {"id": f"codex-{version}-{digest[:8].lower()}", "version": version, "exe": str(exe), "exe_sha256": digest,
             "schema_sha256": _schema_sha(str(exe), codex.MANIFEST["schema_file"], run), "registered_at": time.time()}
    with _lock:
        data = _read()
        data[entry["id"]] = entry
        _write(data)
    return entry


def candidate(cid):
    """The registered entry for `cid`, re-verified against the disk NOW (a launch rechecks the recorded hash)."""
    if not isinstance(cid, str) or not roomconfig.EXE_ID.fullmatch(cid):
        raise VendorError(f"not a candidate id: {cid!r}")
    entry = _read().get(cid)
    if not entry:
        raise VendorError(f"{cid} is not a registered candidate")
    if not os.path.isfile(entry["exe"]):
        raise VendorError(f"{cid}: its binary is gone ({entry['exe']})")
    got = codex.sha256_file(entry["exe"])
    if got.upper() != entry["exe_sha256"].upper():
        raise VendorError(f"{cid}: {entry['exe']} is sha256 {got}, registered as {entry['exe_sha256']}")
    return entry


def manifest_of(cid):
    """The pins a generation on candidate `cid` checks and runs: the fleet's manifest with this identity's binary and schema."""
    entry = candidate(cid)
    return {**codex.MANIFEST, "exe": entry["exe"], "exe_sha256": entry["exe_sha256"], "schema_sha256": entry["schema_sha256"]}


def candidates():
    return sorted(_read().values(), key=lambda e: e["registered_at"])


def available(run=subprocess.run):
    """npm's latest @openai/codex (the channel the side installs come from), else "unknown": never another source."""
    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm:
        return "unknown"
    try:
        r = run([npm, "view", "@openai/codex", "version"], capture_output=True, text=True, timeout=45, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    out = (r.stdout or "").strip()
    return out if r.returncode == 0 and VERSION_RE.fullmatch(out) else "unknown"


def check(run=subprocess.run):
    """The read-only report `python -m room.vendors check` prints."""
    return {"codex": {"pinned_exe": codex.MANIFEST["exe"], "installed": version_of(codex.MANIFEST["exe"], run) or "unknown",
                      "available": available(run), "candidates": [e["id"] for e in candidates()]}}


# ---- the rollout --------------------------------------------------------------------------------------------------------
def preflight(seats, retained_version):
    """-> problems, [] when every Codex seat can roll back. `seats`: [{chair, model}]. The retained pin must be EVIDENCED for
    each seat's model BEFORE any seat moves; a model with no evidence stops the run (no automatic model change)."""
    problems = []
    for s in seats:
        ok = EVIDENCED.get(s["model"])
        if ok is None:
            problems.append(f"{s['chair']}: model {s['model']} has no evidenced Codex version, so no rollback is known")
        elif retained_version not in ok:
            problems.append(f"{s['chair']}: model {s['model']} is not evidenced on retained {retained_version} (evidenced: {list(ok)})")
    return problems


def plan(seats):
    """-> (canary, batches): the first seat holding neither OC nor DESK, then batches of the rest by held roles. DESK moves
    alone, OC last and alone; no batch ever holds both. `seats`: [{chair, roles}]."""
    def keys(s):
        return {roomconfig.role_key(r) for r in s["roles"]}
    owners = set(roomconfig.role_table.OWNER_ROLES)
    oc = [s["chair"] for s in seats if keys(s) & owners]
    desk = [s["chair"] for s in seats if "DESK" in keys(s) and not keys(s) & owners]
    rest = [s["chair"] for s in seats if not keys(s) & (owners | {"DESK"})]
    canary = rest[:1]
    rest = rest[1:]
    batches = [rest[i:i + BATCH] for i in range(0, len(rest), BATCH)] + [[c] for c in desk] + [[c] for c in oc]
    return canary, [b for b in batches if b]


class Job:
    """One rollout of one candidate. `ops` is the room's lifecycle surface (wired in __main__, faked in tests):
        seats()                     -> [{chair, roles, model}] the Codex seats
        retained_version()          -> the version of the pin that stays installed for rollback
        probe(entry)                -> {"ok": bool|None, ...} the oc#217 result (None = unknown)
        move(chair, cid)            -> files the seat's move onto candidate `cid` through the room's handoff; raises on refusal
        ready(chair, cid, since)    -> "ready" | "pending" | "failed:<why>": has that seat's candidate generation booted and echoed
        conflict(chair)             -> why a transition is already open on the chair, else None
    `step()` is called by the daemon tick; it advances at most one state and records it through `note`. Every stop is final."""

    def __init__(self, cid, ops, note, by="oc", clock=time.time, move_timeout=MOVE_TIMEOUT_S):
        self.cid, self.ops, self.note, self.by, self.clock = cid, ops, note, by, clock
        self.state, self.why, self.queue, self.moving, self.done = "new", None, [], [], []
        self.started, self.move_timeout, self.moved_at = clock(), move_timeout, None

    def _stop(self, why):
        self.state, self.why = "stopped", why
        self.note("stopped", why)

    def step(self):
        if self.state in ("stopped", "done"):
            return self.state
        try:
            self._advance()
        except Exception as e:                          # noqa: BLE001 — a stop by name, never a silent half-rollout
            self._stop(f"{type(e).__name__}: {e}")
        return self.state

    def _advance(self):
        if self.state == "new":
            entry = candidate(self.cid)
            seats = self.ops.seats()
            problems = preflight(seats, self.ops.retained_version())
            if problems:
                return self._stop("preflight: " + "; ".join(problems))
            self.entry, self.seats = entry, seats
            self.canary, self.batches = plan(seats)
            self.queue = ([self.canary] if self.canary else []) + self.batches
            self.state = "probe"
            self.note("preflight", f"{len(seats)} Codex seat(s) can roll back; canary {self.canary}, batches {self.batches}")
        elif self.state == "probe":
            res = self.ops.probe(self.entry)
            if res.get("ok") is not True:               # failed or unknown blocks PASS
                return self._stop(f"oc#217 probe {'failed' if res.get('ok') is False else 'unknown'}: {res}")
            self.state = "next"
            self.note("probe", f"oc#217 probe passed on {self.cid}")
        elif self.state == "next":
            if not self.queue:
                self.state = "done"
                return self.note("done", f"{len(self.done)} seat(s) on {self.cid}")
            batch = self.queue[0]
            for chair in batch:
                why = self.ops.conflict(chair)
                if why:
                    return self._stop(f"{chair}: {why}")
            for chair in batch:
                self.ops.move(chair, self.cid)
            self.moving = list(batch)
            self.state, self.moved_at = "wait", self.clock()
            self.note("moving", f"{batch} onto {self.cid}")
        elif self.state == "wait":
            for chair in list(self.moving):
                got = self.ops.ready(chair, self.cid, self.moved_at)
                if got.startswith("failed"):
                    return self._stop(f"{chair}: {got}")
                if got == "ready":
                    self.moving.remove(chair)
                    self.done.append(chair)
            if self.moving and self.clock() - self.moved_at > self.move_timeout:
                return self._stop(f"{self.moving} did not come back on {self.cid} within {self.move_timeout // 60} min")
            if not self.moving:
                batch = self.queue.pop(0)
                self.state = "next"
                self.note("batch_ready", f"{batch} are back on {self.cid}")

    def status(self):
        return {"candidate": self.cid, "state": self.state, "why": self.why, "moving": list(self.moving),
                "done": list(self.done), "queue": [list(b) for b in self.queue], "by": self.by, "started": self.started}


class RoomOps:
    """The Job's `ops` on the live room. A seat moves by the room's existing handoff lifecycle only: the candidate's launch row
    becomes the chair's pending target (requests.set_target, which orders the seat to hand off), and the handoff request the
    seat then files carries it, so occupancy.handoff's fences (one open handoff per chair, the idle check, a failed boot leaves
    the predecessor current) all apply. Nothing here spawns, stops or restarts a process itself."""

    def __init__(self, cfg_of, occupancy, requests_of, events, probe=None, run=subprocess.run):
        self.cfg_of, self.occupancy, self.requests_of, self.events = cfg_of, occupancy, requests_of, events
        self.probe_fn, self.run = probe, run

    def seats(self):
        cfg = self.cfg_of()
        return [{"chair": name, "roles": list(c.roles), "model": cfg.model_of(name)}
                for name, c in sorted(cfg.chairs.items())
                if c.vendor == "codex" and (c.arc or config.ROOM_ARC) == config.ROOM_ARC and self.occupancy.ref(name) is not None]

    def retained_version(self):
        return version_of(codex.MANIFEST["exe"], self.run) or "unknown"

    def probe(self, entry):
        from . import vendor_probe
        return (self.probe_fn or vendor_probe.run)(entry)

    def conflict(self, chair):
        occ, reqs = self.occupancy, self.requests_of()
        if occ.ref(chair, "candidate") is not None or occ.ref(chair, "prev") is not None:
            return "a handoff is already open on this chair"
        if reqs is not None and reqs.target_for(chair) is not None:
            return "a pending target already exists for this chair"
        return None

    def move(self, chair, cid):
        row =self.cfg_of().chairs[chair]
        launch = roomconfig.chair_row(roomconfig.parse_chair(chair, dict(roomconfig.chair_row(row), exe=cid)))
        reqs = self.requests_of()
        if reqs is None:
            raise VendorError("the request service is not up")
        reqs.set_target(chair, "codex", launch.get("models") or {}, launch,
                        note=f"The room is moving {chair} onto Codex candidate {cid}: your successor boots on that binary.",
                        by="room")

    def ready(self, chair, cid, since):
        """ready: a vendor_gen_ready for `chair` on `cid` since `since` (its accepted boot ack, the generation's own tool echo) AND
        an occupant_activated for that same generation: a boot that acked while its predecessor was busy is not current until it
        is promoted, which emits no second ready, so the two are joined by generation in whatever order they arrive.
        failed: that chair's candidate generation failed since then."""
        from . import clock as clk
        up, current = set(), set()
        for e in self.events():
            meta = e.get("meta") or {}
            if chair not in (e.get("to") or ()) or (clk.epoch(e.get("ts")) or 0) < since:
                continue
            gen, event = meta.get("generation"), meta.get("event")
            if event == "vendor_gen_ready" and meta.get("candidate") == cid and gen is not None:
                up.add(gen)
            elif event == "occupant_activated" and gen is not None:
                current.add(gen)
            elif event == "occupant_candidate_failed":
                return f"failed:{e.get('body')}"
        return "ready" if up & current else "pending"


class Service:
    """The daemon's vendor surface (mcp `vendor`): one rollout Job at a time, stepped by the daemon tick. A restart drops the
    job (it is memory); seats already moved keep the candidate through their persisted launch rows."""

    def __init__(self, ops, note, clock=time.time):
        self.ops, self.note, self.clock, self.job = ops, note, clock, None
        self._lock = threading.Lock()

    def check(self):
        return check(self.ops.run)

    def register(self, version):
        return register(version, self.ops.run)

    def start(self, cid, by):
        with self._lock:
            if self.job is not None and self.job.state not in ("done", "stopped"):
                raise VendorError(f"a rollout of {self.job.cid} is already {self.job.state}")
            candidate(cid)
            self.job = Job(cid, self.ops, lambda kind, text: self.note(f"vendor_{kind}", text, by=by, candidate=cid), by, self.clock)
            self.note("vendor_started", f"vendor rollout of {cid} filed by {by['chair']} generation {by['generation']}", by=by, candidate=cid)
            return self.job.status()

    def status(self):
        return self.job.status() if self.job is not None else {"state": "none"}

    def pass_(self):
        with self._lock:
            job = self.job
        if job is not None:
            job.step()


def main(argv=None):
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv != ["check"]:
        print("usage: python -m room.vendors check", file=sys.stderr)
        return 2
    print(json.dumps(check(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
