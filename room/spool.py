"""The receipt spool's reader (outage fix, oc g191 candidate 3): the room side of the room-receipts mod's local spool.

The mod writes one JSON file per batch into <chair dir>/receipt_spool and never touches the network. This reads them on
the roster tick and hands each to `Receipts.take`, then deletes it:

    batch   <nonce>-<seq8>.json              {"nonce", "seq", "generation", "batch": <the /api/chair/receipt body>}
    marker  <nonce>-overflow-<rev8>.json     {"nonce", "rev", "generation", "batch": <a counts-only body>}

`generation` is the g<N> the mod's directory is, or null for a directory with none. The reader refuses a file whose
generation is not its directory's, and attributes every record to its directory's.

The nonce is drawn once per mod load, so a name is never reused across reloads, and no file is ever rewritten: a marker
revision is a new file, so a delete can only ever remove what was read. A file's id is its name without `.json`;
`Receipts` records the id in the same event as the rows, so a file read twice, across a crash between take() and the
delete or across a restart, takes nothing the second time, however many receipts came in between. An id is kept in memory
only while its file may be on disk (`Receipts.know` before a directory's first scan, `forget` after the delete).

A READ THAT FAILS is one of two things. A TRANSIENT failure (the file cannot be opened or read, take() raised, the delete
failed) is retried with a bounded backoff (1, 2, 4 ... 64 passes) and never given up on. A STABLE invalid file (it parses
as nothing the room takes: torn JSON that stopped growing, a missing field, a generation that is not its directory's, a
validation refusal) is kept and named, and retried only when its size or mtime changes, so a writer that finishes the same
file is read on the next pass with no restart. A bad file's memory entry goes when the file does, so it cannot grow.

A DIRECTORY LISTING has three states: missing (empty, normal), ok, and unknown (the listing failed). Unknown never reads
as empty: it clears nothing, retires nothing and primes nothing.

Said plainly: telemetry, best-effort. A marker's `dropped` is what the mod knew it lost, a floor, cumulative per load,
never summed; a marker write that failed, or a loss after the mod's last successful write, is not seen here.
"""
import json
import os
import re

from .writes import RoomError

DIR = "receipt_spool"
CAP_FILES = 100          # batch files the mod writes before it holds rows in its ring instead (the mod's CAP_FILES)
CAP_MARKERS = 20         # marker files likewise, a cap of their own (the mod's CAP_MARKERS)
FILE_MAX = 1024 * 1024   # a bigger file is named, not read
PER_PASS = 50
BACKOFF_MAX = 63         # passes a transient failure waits at most (2**n - 1, capped)
UNKNOWN_EVERY = 12       # a predecessor whose process cannot be proven ended is listed every this many passes
BATCH = re.compile(r"^[0-9a-f]{32}-\d{8}\.json$")
MARKER = re.compile(r"^[0-9a-f]{32}-overflow-\d{8}\.json$")
GEN = re.compile(r"^g(\d+)$")


def _names(chair_dir):
    """-> (names, state). The spool's file names, sorted, and "ok"; ([], "missing") when there is no spool dir;
    ([], "unknown") when the listing failed for any other reason."""
    try:
        with os.scandir(os.path.join(chair_dir, DIR)) as it:
            return sorted(e.name for e in it if e.is_file() and (BATCH.match(e.name) or MARKER.match(e.name))), "ok"
    except (FileNotFoundError, NotADirectoryError):
        return [], "missing"
    except OSError:
        return [], "unknown"


def _gen_of(path):
    m = GEN.match(os.path.basename(os.path.normpath(path)))
    return int(m.group(1)) if m else None


def _sig(path):
    try:
        st = os.stat(path)
        return st.st_size, st.st_mtime_ns
    except OSError:
        return None


class Spool:
    def __init__(self, receipts, events=None, per_pass=PER_PASS):
        """`events`: a callable giving the log's usage_receipt events, read once per spool directory before its first scan."""
        self.receipts, self.events, self.per_pass = receipts, events, per_pass
        self.bad = {}                       # (chair_dir, name) -> {"why", "sig", "fails", "skip"}; goes when the file goes
        self.looked = set()                 # directories whose on-disk ids were looked up in the log

    def _fail(self, key, why, sig, transient):
        e = self.bad.get(key) or {"fails": 0, "skip": 0}
        e["why"] = why
        if transient:
            e["fails"] += 1
            e["skip"], e["sig"] = min(2 ** (e["fails"] - 1) - 1, BACKOFF_MAX), None
        else:
            e["sig"], e["skip"] = sig, 0
        self.bad[key] = e
        return "bad"

    def _one(self, chair, arc, generation, path, name, key):
        spool = name[:-len(".json")]
        before = _sig(path)                     # the signature the bytes below were read under, not after: a writer that
        try:                                    # finishes mid-read must still look changed on the next pass
            if os.path.getsize(path) > FILE_MAX:
                return self._fail(key, f"over {FILE_MAX} bytes", before, transient=False)
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError as e:
            return self._fail(key, f"{type(e).__name__}: {e}", before, transient=True)
        try:
            doc = json.loads(raw)
            if doc["generation"] != generation:     # the file says which generation wrote it; its directory must agree
                raise ValueError(f"file says generation {doc['generation']!r}, its directory is {generation!r}")
            body = doc["batch"]
        except (ValueError, KeyError, TypeError, RecursionError) as e:    # torn or wrong (a deep nest is RecursionError): stable until its size or mtime changes
            return self._fail(key, f"{type(e).__name__}: {e}", before, transient=False)
        try:
            got = self.receipts.take(chair, arc, generation, body, spool=spool)
        except RoomError as e:                  # the room refuses this body: stable until the file changes
            return self._fail(key, f"{type(e).__name__}: {e}", before, transient=False)
        except Exception as e:                  # noqa: BLE001 - the log or store failed, not the file: retried
            return self._fail(key, f"{type(e).__name__}: {e}", before, transient=True)
        try:
            os.remove(path)                     # only after take() returned
        except FileNotFoundError:
            pass                                # already gone: taken, and nothing left to delete
        except OSError as e:
            return self._fail(key, f"taken, not deleted: {type(e).__name__}", before, transient=True)
        self.receipts.forget(chair, spool)
        self.bad.pop(key, None)
        return "known" if got["event"] is None else "taken"

    def scan(self, chair, arc, generation, chair_dir):
        """One pass over one chair's spool. -> {"taken", "known", "bad", "stale", "left", "at_cap", "files", "state"}.
        `files` is how many spool files the pass saw, `stale` how many of those were bad files skipped unchanged (not
        evidence the mod is writing), `state` is missing | ok | unknown. Never raises on a file; a failing `events()` or
        `know()` propagates to `run_pass`, which names it; `looked` stays unset, so the directory is retried and nothing is ingested unprimed."""
        out = {"taken": 0, "known": 0, "bad": 0, "stale": 0, "left": 0, "at_cap": False, "files": 0}
        names, out["state"] = _names(chair_dir)
        if out["state"] != "ok":
            return out                      # missing is the normal case; unknown is neither empty nor cleared
        out["files"] = len(names)
        if self.events is not None and chair_dir not in self.looked:
            self.receipts.know(self.events(), {(chair, n[:-len(".json")]) for n in names})
            self.looked.add(chair_dir)
        out["at_cap"] = (sum(1 for n in names if BATCH.match(n)) >= CAP_FILES
                         or sum(1 for n in names if MARKER.match(n)) >= CAP_MARKERS)
        for k in [k for k in self.bad if k[0] == chair_dir and k[1] not in names]:
            del self.bad[k]                 # the file is gone: so is what we remembered of it, including its id in the receipts
            self.receipts.forget(chair, k[1][:-len(".json")])
        root, budget = os.path.join(chair_dir, DIR), self.per_pass
        for name in [n for n in names if BATCH.match(n)] + [n for n in names if MARKER.match(n)]:
            path, key = os.path.join(root, name), (chair_dir, name)
            e = self.bad.get(key)
            if e and (e["skip"] > 0 or (e["sig"] is not None and _sig(path) == e["sig"])):
                e["skip"] = max(0, e["skip"] - 1)
                out["bad"] += 1
                out["stale"] += 1
            elif budget <= 0:
                out["left"] += 1
            else:
                budget -= 1
                out[self._one(chair, arc, generation, path, name, key)] += 1
        return out


class Silence:
    """The room-side UNKNOWN signal (oc g191, REV room:185203): a chair launched with the mod whose turns advance but
    whose spool shows no file. It asks the mod nothing: it compares the roster row's turn counter with the files the
    reader sees. A mod not loaded, a ROOM_CHAIR_DIR that points elsewhere, a dead write path and a marker that could not
    be written all look the same from here, and the loss is UNKNOWN: this never claims a count. State is per
    (chair, generation) and is dropped when the handle goes. A bad file skipped unchanged is not a file seen."""
    TURNS = 3           # distinct turn values seen since the last file (or since the first, if none ever came)
    GRACE_S = 120       # and at least this long since that file; a flush follows every turn end, so this is generous

    def __init__(self):
        self.h = {}

    def seen(self, chair, generation, turn, files, now):
        """-> "silent" on the pass that opens an episode, "cleared" on the pass that closes one, else None."""
        s = self.h.setdefault((chair, generation), {"turns": set(), "ref": None, "silent": False})
        if files:
            s["turns"].clear()
            s["ref"] = now
            if s["silent"]:
                s["silent"] = False
                return "cleared"
            return None
        if isinstance(turn, int) and not isinstance(turn, bool) and turn not in s["turns"]:
            s["turns"].add(turn)
            if s["ref"] is None:
                s["ref"] = now
        if not s["silent"] and len(s["turns"]) >= self.TURNS and now - s["ref"] >= self.GRACE_S:
            s["silent"] = True
            return "silent"
        return None

    def state(self, chair, generation):
        s = self.h.get((chair, generation))
        return {"turns_seen": len(s["turns"]), "since": s["ref"]} if s else {}

    def keep(self, live):
        for k in [k for k in self.h if k not in live]:
            del self.h[k]


def shim_running(gdir):
    """True: the generation's shim runs. False: its report says it ended, or its recorded shim is gone. None: no
    parsable report, so the room cannot prove which process the dir names (shim.live_reports reads it the same way)."""
    from . import shim
    try:
        with open(os.path.join(gdir, "shim.json"), encoding="utf-8") as fh:
            r = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(r, dict):
        return None
    if r.get("exit_code") is not None:
        return False
    if r.get("shim_pid") and r.get("shim_created"):
        return bool(shim.alive(r["shim_pid"], r["shim_created"]))
    return None


class Reach:
    """Which generation directories one chair's pass lists, so a tick scales with live spool and not with history. The
    current dir is always listed. One sweep of the chair's history per daemon life finds the predecessors (a sweep whose
    listing failed is tried again next pass). A predecessor leaves the list only on POSITIVE terminal evidence, its
    recorded process ended (`running` says False), AND a later scan whose listing succeeded finds it empty (a directory
    that is not there counts as empty). One whose
    process cannot be proven either way is still monitored, every UNKNOWN_EVERY passes (every pass while it holds
    files or its listing fails): a missing or unreadable report is not an ended process. `running` is `shim_running`'s
    shape. A succession adds the old current dir to the list."""

    def __init__(self, running=shim_running):
        self.running = running
        self.chairs = {}      # chair -> {"cur", "active": {generation: dir}, "slow": {generation}, "n": passes}

    def visit(self, chair, handle_dir):
        """-> [(generation, dir)]: the current dir first, then the predecessors listed this pass."""
        cdir, cur = os.path.normpath(handle_dir), _gen_of(handle_dir)
        if cur is None:
            return [(None, cdir)]
        s = self.chairs.get(chair)
        if s is None:
            base = os.path.dirname(cdir)
            try:
                sweep = {int(GEN.match(n).group(1)): os.path.join(base, n) for n in os.listdir(base) if GEN.match(n)}
            except OSError:
                return [(cur, cdir)]                # the sweep failed: not swept, so it runs again next pass
            sweep.pop(cur, None)
            s = self.chairs[chair] = {"cur": cur, "active": sweep, "slow": set(), "n": 0}
        elif s["cur"] != cur:
            s["active"][s["cur"]] = os.path.join(os.path.dirname(cdir), f"g{s['cur']}")
            s["slow"].discard(s["cur"])
            s["active"].pop(cur, None)
            s["slow"].discard(cur)
            s["cur"] = cur
        s["n"] += 1
        due = s["n"] % UNKNOWN_EVERY == 0
        return [(cur, cdir)] + [(g, d) for g, d in sorted(s["active"].items()) if g not in s["slow"] or due]

    def verdict(self, gdir):
        """"ended" (positive evidence), "running", or "unknown" (no proof either way)."""
        r = self.running(gdir)
        return "unknown" if r is None else "running" if r else "ended"

    def note(self, chair, generation, verdict, got):
        """What a pass learned about a listed predecessor: retire it, or decide how often to list it next."""
        s = self.chairs[chair]
        if got["state"] == "unknown" or got["files"]:
            s["slow"].discard(generation)                  # a failed listing or files to read: back on every pass
        elif verdict == "ended":
            s["active"].pop(generation, None)               # ended, then seen empty with a listing that worked
            s["slow"].discard(generation)
        elif verdict == "unknown":
            s["slow"].add(generation)
        else:
            s["slow"].discard(generation)

    def listed(self, chair):
        s = self.chairs.get(chair)
        return sorted(s["active"]) if s else []


def run_pass(spool, silence, handles, turns, mods_of, arc_of, now, on_silent=None, reach=None):
    """One roster-tick pass over every mod-on chair's spool. `handles`: chair -> runtime handle (a dict with `dir` and
    `generation`; a Codex chair's handle is not one and is skipped); `turns`: chair -> the roster row's turn. Each chair
    is its own try, so one bad directory cannot cost another. -> {"errors": [...], "at_cap": [...], "silent": [...]}:
    the lists are what to show now, and the caller sets or clears the room's `receipts` error from them."""
    out = {"errors": [], "at_cap": [], "silent": []}
    reach = reach or Reach()
    live = set()
    for chair, h in sorted(handles.items()):
        if not isinstance(h, dict) or not h.get("dir") or not mods_of(chair):
            continue
        gen = _gen_of(h["dir"])
        live.add((chair, gen))
        try:
            # The current directory and every predecessor worth listing are read, each attributed to the generation of
            # the directory that holds it: a predecessor's last files are written as it exits and are read after its
            # successor is seated. Silence watches the current generation's directory only.
            cur = {"files": 0, "stale": 0}
            bad = unknown = 0
            for g, d in reach.visit(chair, h["dir"]):
                verdict = None if g == gen else reach.verdict(d)       # judged BEFORE the scan: ended, then seen empty
                got = spool.scan(chair, arc_of(chair), g, d)
                bad += got["bad"]               # stale ones stay named every pass; they just are not evidence for Silence
                unknown += got["state"] == "unknown"
                if got["at_cap"] and chair not in out["at_cap"]:
                    out["at_cap"].append(chair)
                if g == gen:
                    cur = got
                else:
                    reach.note(chair, g, verdict, got)
            # A listing that failed is no evidence either way, so Silence does not see that pass at all.
            verdict = (None if cur.get("state") == "unknown"
                       else silence.seen(chair, gen, turns.get(chair), cur["files"] - cur["stale"], now))
            if bad:
                out["errors"].append(f"{chair}: {bad} spool file(s) unreadable")
            if unknown:
                out["errors"].append(f"{chair}: {unknown} spool dir(s) could not be listed")
            if verdict == "silent" and on_silent is not None:
                on_silent(chair, gen, silence.state(chair, gen))
            if silence.h.get((chair, gen), {}).get("silent"):
                out["silent"].append(chair)
        except Exception as e:          # noqa: BLE001 - named in the error line; the next chair still runs
            out["errors"].append(f"{chair}: {type(e).__name__}: {e}")
    silence.keep(live)
    return out
