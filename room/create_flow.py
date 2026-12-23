"""P46-1 (G119): Create Room as one recorded flow. The engine only; the step bodies are room/create_steps.py and the other steps' modules.

A flow is one JSON record, `<machine>\\creates\\<create_id>.json`, beside the machine registry (not a room home: registry.create refuses a
non-empty home, and the early steps run before one exists). It lists the steps in run order, each with a state:

    pending | running | waiting | done | kept | failed | skipped

A step is four functions and only the runner writes the record (the contract: _scratch/engi3/P46-0_step_interface.md):

    prepare(ctx)             pure reads -> an intent dict, or a final Result when no work is needed or the state is already wrong
    -- the runner persists {running, intent} --
    apply(ctx, intent)       the one side effect -> an applied dict (the provenance facts it made)
    readback(ctx, intent)    pure reads of the real state -> an observed dict
    verdict(ctx, intent, applied, observed) -> Result

A step found `running` after a crash (intent persisted, outcome not) goes to readback first, never straight to apply: `provenance`
says the effect is "ours" (its own stamp, so adopt it as kept), "none" (no trace: apply), or "foreign" (the identifier is taken
and the stamp is not this create's: failed, naming it; only an explicit adopt Resume passes). Nothing is adopted on a bare match.

The flow's outcome is computed from the steps on every read: failed, running, waiting, paused (a wait whose watch ended, or
start_now off) or green (every step done, kept or skipped AND the `verify` step done or kept). Progress never needs the page: a finite
watch advances a waiting flow, and a daemon start re-arms each running or waiting one (credential_watch's pattern, room/credential_watch.py);
a paused one, whose watch window ended, waits for a person's Resume.
"""
import dataclasses
import json
import math
import pathlib
import re
import threading
import time
import uuid

from . import create_copy, jsonstore, registry

STEP_NAMES = ("check", "scaffold", "git", "registry", "trust", "task", "boot", "seats", "guest", "remote","push", "card", "verify")
FINAL = frozenset({"done", "kept", "skipped"})
STATES = frozenset(FINAL | {"pending", "running", "waiting", "failed"})
WATCH_WINDOW_S, WATCH_TICK_S = 1800, 5          # the window covers the new room's OC booting, filling its card and revw reviewing it
CREATE_ID = re.compile(r"[0-9a-f]{32}")
REASON_CAP = 500
SAVE_TRIES, SAVE_WAIT_S = 3, 0.05              # a status GET reading the record can hold it open when the atomic replace runs (Windows)


class StepError(Exception):
    """A step's named refusal. `status` is the HTTP status create_core answers with when the flow stops on it."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


@dataclasses.dataclass
class Result:
    state: str
    reason: str = None
    echo: dict = None          # what the step changed or found, as the page shows it: never project_dir, room_home or a secret
    prompt: str = None         # the Decision Desk or Commands item a waiting step is blocked on
    again: bool = False        # from a verdict: the effect must be made again next time (a push that needed the owner's tap): applied is cleared


def done(echo=None):
    return Result("done", None, echo)


def kept(reason, echo=None):
    return Result("kept", reason, echo)


def skipped(reason):
    return Result("skipped", reason)


def failed(reason, echo=None):
    return Result("failed", reason, echo)


def waiting(reason, prompt=None):
    return Result("waiting", reason, None, prompt)


class Step:
    """One step of the flow. The defaults make an effect-free step: prepare must be overridden."""
    name = ""

    def prepare(self, ctx):
        raise NotImplementedError

    def apply(self, ctx, intent):
        return {}

    def readback(self, ctx, intent):
        return {}

    def provenance(self, ctx, intent, observed):
        return "none"

    def adopted(self, ctx, intent, observed):
        """The applied dict to record when an interrupted run's own effect is adopted (it carries `room_id` for the registry step)."""
        return {}

    def verdict(self, ctx, intent, applied, observed):
        return done()


class Ctx:
    """What a step reads: the form, the earlier steps' records, the room id once registry has run, and whether the owner passed `adopt`
    (true only while the first step a Resume executes runs; Flow.advance clears it after that step)."""

    def __init__(self, record, adopt=False, resume=False):
        self.record, self.form, self.adopt, self.resume = record, record["form"], adopt, resume
        self.create_id = record["create_id"]

    @property
    def room_id(self):
        return self.record["room_id"]

    def prior(self, name):
        return next((step for step in self.record["steps"] if step["step"] == name), None)


def creates_dir():
    return registry.machine_path().parent / "creates"


class Store:
    """The records on disk. One lock per create_id inside this process; an atomic replace on disk."""

    def __init__(self, directory=None):
        self.directory, self._locks, self._guard = directory, {}, threading.Lock()

    def folder(self):
        return pathlib.Path(self.directory) if self.directory else creates_dir()

    def path(self, create_id):
        if not isinstance(create_id, str) or not CREATE_ID.fullmatch(create_id):
            raise StepError(400, f"create_id must be 32 lowercase hex characters: {create_id!r}")
        return self.folder() / f"{create_id}.json"

    def lock(self, create_id):
        with self._guard:
            return self._locks.setdefault(create_id, threading.RLock())

    def load(self, create_id):
        """-> the record, or None. A denied read (the atomic replace can race it on Windows) is retried as a save is; any other
        failure, or the last, is a named StepError."""
        for attempt in range(SAVE_TRIES):
            try:
                data = json.loads(self.path(create_id).read_text(encoding="utf-8"))
                return data if isinstance(data, dict) and isinstance(data.get("steps"), list) else None
            except FileNotFoundError:
                return None
            except (OSError, ValueError) as exc:
                if not isinstance(exc, PermissionError) or attempt == SAVE_TRIES - 1:
                    raise StepError(500, f"create record {create_id} will not read ({type(exc).__name__})") from None
            time.sleep(SAVE_WAIT_S)

    def save(self, record):
        """Atomic. A held-open destination is retried a few times; any other failure, or the last, is a named StepError that says the
        last good record is kept (the atomic replace never tears it), so a Resume reads back from it."""
        record["ts"] = time.time()
        path = self.path(record["create_id"])
        for attempt in range(SAVE_TRIES):
            try:
                return jsonstore.write_atomic(path, record)
            except PermissionError as exc:
                if attempt < SAVE_TRIES - 1:
                    time.sleep(SAVE_WAIT_S)
                    continue
                failure = exc
            except OSError as exc:
                failure = exc
            break
        raise StepError(500, f"create {record['create_id']} was not written ({type(failure).__name__}); the last saved record is kept, "
                             "Resume reads back from it")

    def discard_unstarted(self, record):
        """P46-6 F5: remove a refused create's own record, only when it proves nothing happened: no room id, the check step failed with no
        intent or applied, and every later step still pending with no intent, applied or echo. Any other record, an ambiguous one included,
        stays for a Resume. -> True when removed."""
        first, rest = record["steps"][0], record["steps"][1:]
        if record["room_id"] is not None or first["step"] != "check" or first["state"] != "failed" or first["intent"] or first["applied"]:
            return False
        if any(step["state"] != "pending" or step["intent"] or step["applied"] or step["echo"] for step in rest):
            return False
        with self.lock(record["create_id"]):
            try:
                self.path(record["create_id"]).unlink()
            except OSError:
                return False                   # a record that will not go stays; the Refusal is the same
        return True

    def drop(self, create_id):
        """P46-12: remove a discarded create's live record (its receipt is written first). The caller holds the lock. -> True when gone."""
        try:
            self.path(create_id).unlink(missing_ok=True)
        except OSError:
            return False
        return True

    def ids(self):
        try:
            return sorted(p.stem for p in self.folder().glob("*.json") if CREATE_ID.fullmatch(p.stem))
        except OSError:
            return []


RECENT_CAP = 20


def recent(store, limit=RECENT_CAP):
    """P46-22: the creates on disk, newest first, at most `limit`, as {creates: [{create_id, room_id, project_dir, outcome, ts}], skipped}. A strict
    scan: a missing folder is the one honest empty list, any other OSError is a named 500 (Store.ids would hide it as []), and a file that is not a
    readable create record, or whose id, room, folder, steps or ts do not hold their shape, is counted in `skipped`, never listed and never fatal.
    No form, step text or secret is returned; a Discard drops the record, so a discarded create is not here (its receipt answers create_status)."""
    try:
        names = [entry.name for entry in store.folder().iterdir()]
    except FileNotFoundError:
        return {"creates": [], "skipped": 0}
    except OSError as exc:
        raise StepError(500, f"the create records will not list ({type(exc).__name__})") from None
    rows, skipped = [], 0
    for name in names:
        create_id = name[:-len(".json")] if name.endswith(".json") else ""
        if not CREATE_ID.fullmatch(create_id):
            continue                                   # not a record file at all (a temp or stray name)
        try:
            record = store.load(create_id)
            folder, ts = record["form"]["project_dir"], record["ts"]
            if record["create_id"] != create_id or not isinstance(folder, str) or isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(ts) \
                    or not (record["room_id"] is None or isinstance(record["room_id"], str)):
                raise ValueError(create_id)
            rows.append({"create_id": create_id, "room_id": record["room_id"], "project_dir": folder, "outcome": outcome(record), "ts": ts})
        except (StepError, KeyError, TypeError, ValueError, AttributeError):      # load() answers None for a file that is not a record: the TypeError above
            skipped += 1
    rows.sort(key=lambda row: row["ts"], reverse=True)
    return {"creates": rows[:limit], "skipped": skipped}


def _row(name, attempt=0):
    return {"step": name, "state": "pending", "reason": None, "echo": None, "intent": None, "applied": None, "prompt": None,
            "attempt": attempt, "ts": None}


def new_record(store, form, names, clock=time.time):
    """A fresh pending record for `form` (the validated create fields, no secret), saved. -> the record."""
    record = {"create_id": uuid.uuid4().hex, "room_id": None, "form": dict(form), "watch": None, "ts": clock(),
              "steps": [_row(name) for name in names]}
    store.save(record)
    return record


def outcome(record):
    """failed | running | waiting | paused | green, from the steps alone."""
    steps = record["steps"]
    states = [step["state"] for step in steps]
    if "failed" in states:
        return "failed"
    if "waiting" in states:                            # a waiting step holds every step after it, so the flow waits
        ended = (record.get("watch") or {}).get("state") == "ended"
        return "paused" if ended or record["form"].get("start_now", True) is not True else "waiting"
    if any(s in ("pending", "running") for s in states):
        return "running"
    verify = next((step for step in steps if step["step"] == "verify"), None)
    return "green" if verify is not None and verify["state"] in ("done", "kept") else "running"


def _words(step, flow_outcome, now):
    """P54-5: a step's plain title and line, and for a waiting step how long it has waited (`elapsed_s`, from the server's clock; None when the
    record has no `since`) and the line that says what it waits on (`hint`, None when its own reason is the thing to read)."""
    title, blurb = create_copy.STEPS.get(step["step"], (step["step"], None))
    since = step.get("since")
    waiting_now = step["state"] == "waiting"
    elapsed = max(0.0, now - since) if waiting_now and isinstance(since, (int, float)) and not isinstance(since, bool) else None
    hint = create_copy.hint(step["step"], step["reason"], elapsed, WATCH_WINDOW_S, flow_outcome == "paused") if waiting_now else None
    return {"title": title, "blurb": blurb, "elapsed_s": None if elapsed is None else int(elapsed), "hint": hint}


def view(record, now=None):
    """The record as the page reads it. No form, intent or applied: those hold paths and ids a page does not need. A step's `reason` is the
    failing call's own text and may name a path; the page is the owner's local cockpit, so it is served as is."""
    now, flow_outcome = time.time() if now is None else now, outcome(record)
    return {"create_id": record["create_id"], "room_id": record["room_id"], "outcome": flow_outcome, "watch": record.get("watch"),
            "steps": [{**{key: step[key] for key in ("step", "state", "reason", "echo", "prompt", "attempt", "ts")}, **_words(step, flow_outcome, now)}
                      for step in record["steps"]],
            **({"discarding": True} if record.get("discarding") else {})}


def _reason(exc):
    return f"{type(exc).__name__}: {exc}"[:REASON_CAP]


class Flow:
    """One create. `steps` maps a step name to its Step; a record step with no body is `waiting` ("not built") so it never reads green."""

    def __init__(self, store, steps, create_id):
        self.store, self.steps, self.create_id = store, steps, create_id

    def record(self):
        return self.store.load(self.create_id)

    def advance(self, until=None, resume=False, adopt=False):
        """Run, in order, every step not done, kept or skipped, persisting after each transition; stop at the first failed or waiting
        step, or after `until`. A failed step, and a waiting step that names a prompt (the owner's tap, a Desk item), are retried only when
        `resume` is true (a person asked); the watch never retries one, so a push that waits on a tap is not sent twice. A Resume of a failed step
        clears its `applied` and keeps its intent, so the run reads back first and applies again only when provenance says nothing is there
        (a failed verdict over an effect already made is then judged afresh, never replayed). -> the record."""
        with self.store.lock(self.create_id):
            record = self.store.load(self.create_id)
            if record is None:
                raise StepError(404, f"no create record {self.create_id}")
            if record.get("discarding"):                   # P46-12: a discard is unwinding this create; nothing may run or recreate what it undoes
                return record
            if resume:
                self._upgrade(record)
                record["watch"] = None                 # a person asked: an ended watch must not hold a waiting flow at paused
            ctx = Ctx(record, adopt, resume)
            for rec in record["steps"]:
                if rec["state"] in FINAL:
                    if rec["step"] == until:
                        break
                    continue
                if not resume and (rec["state"] == "failed" or (rec["state"] == "waiting" and rec["prompt"])):
                    break
                if resume and rec["state"] == "failed":
                    rec["applied"] = None                  # a person asked: the intent stays, so the run reads back first (provenance), then applies again
                self._run(ctx, rec)
                ctx.adopt = False                          # The owner's adopt covers the first step this run executes, never a later one
                if rec["state"] in ("failed", "waiting") or rec["step"] == until:
                    break
            try:
                self.store.save(record)
            except StepError:                          # _put already named it on the step; the caller still gets the record and its id
                pass
            return record

    def _upgrade(self, record):
        """A record written before a step body existed lacks that step: add it, pending, in STEP_NAMES order (a Resume only; the watch
        never changes a record's shape). `verify` is pure reads, so it is reset to pending: a verify that was done before the new steps
        and clauses existed must not stand."""
        steps = record["steps"]
        order = {name: i for i, name in enumerate(STEP_NAMES)}
        for name in STEP_NAMES:
            if name in self.steps and all(rec["step"] != name for rec in steps):
                after = next((i for i, rec in enumerate(steps) if order.get(rec["step"], -1) > order[name]), len(steps))
                steps.insert(after, _row(name))
        for i, rec in enumerate(steps):
            if rec["step"] == "verify" and rec["state"] in FINAL:
                steps[i] = _row("verify", rec["attempt"])

    def _put(self, ctx, rec, result):
        rec.update(state=result.state, reason=result.reason, prompt=result.prompt, echo=result.echo, ts=time.time())
        if result.again:                               # the intent stays; the next run reads back (provenance) and applies again
            rec["applied"] = None
        try:
            self.store.save(ctx.record)
        except StepError as exc:                       # the effect is made and the record will not save: end failed by name, never a bare raise
            rec.update(state="failed", reason=exc.message, echo={"status": exc.status})

    def _run(self, ctx, rec):
        step = self.steps.get(rec["step"])
        if step is None:
            return self._put(ctx, rec, waiting(f"step body not built: {rec['step']}"))
        rec["attempt"] += 1
        if ctx.resume or rec["state"] not in ("running", "waiting") or rec.get("since") is None:
            rec["since"] = time.time()                 # P54-5: when this wait began; a re-run of a step already running or waiting keeps it, a Resume starts it over
        rec["state"], rec["ts"] = "running", time.time()
        try:
            result = self._phases(step, ctx, rec)
        except StepError as exc:
            result = failed(exc.message, {"status": exc.status})
        except Exception as exc:                       # a step never raises past the runner
            result = failed(_reason(exc))
        self._put(ctx, rec, result)

    def _phases(self, step, ctx, rec):
        if rec["applied"] is not None:                 # the effect is made: judge it again (a step that waited on the world)
            return step.verdict(ctx, rec["intent"], rec["applied"], step.readback(ctx, rec["intent"]))
        if rec["intent"] is None:
            got = step.prepare(ctx)
            if isinstance(got, Result):
                return got
            rec["intent"] = got
            self.store.save(ctx.record)                # the intent is on disk before the effect
        else:                                          # intent persisted, outcome not: a crash. Read back first.
            observed = step.readback(ctx, rec["intent"])
            seen = step.provenance(ctx, rec["intent"], observed)
            if seen == "foreign" and not ctx.adopt:
                return failed("an identifier this step meant to create is taken and is not provably this create's; Resume with adopt "
                              "only after checking what is there")
            if seen in ("ours", "foreign"):
                applied, room_id = step.adopted(ctx, rec["intent"], observed), ctx.record["room_id"]
                self._applied(ctx, rec, applied)
                judged = step.verdict(ctx, rec["intent"], applied, observed)
                if judged.state in FINAL:
                    return kept("adopted after an interrupted run" if seen == "ours" else "adopted by an explicit Resume", judged.echo)
                if judged.state == "failed":           # a refused adoption pins nothing: the next Resume reads back again
                    rec["applied"], ctx.record["room_id"] = None, room_id
                return judged
        applied = step.apply(ctx, rec["intent"])
        self._applied(ctx, rec, applied)
        return step.verdict(ctx, rec["intent"], applied, step.readback(ctx, rec["intent"]))

    def _applied(self, ctx, rec, applied):
        rec["applied"] = applied
        if isinstance(applied, dict) and applied.get("room_id"):
            ctx.record["room_id"] = applied["room_id"]
        self.store.save(ctx.record)


def _waits_on_prompt(record):
    return any(step["state"] == "waiting" and step["prompt"] for step in record["steps"])


_WATCHES, _GUARD = {}, threading.Lock()


def _say(text):
    print(text, flush=True)


def _end(store, create_id, why, say):
    with store.lock(create_id):
        record = store.load(create_id)
        if record is not None:
            record["watch"] = {"state": "ended", "why": why, "ts": time.time()}
            store.save(record)
    say(f"create {create_id[:8]}: watch ended: {why}")


def _watch(make_flow, store, create_id, generation, say, window_s, tick_s, sleep, clock):
    deadline = clock() + window_s
    while True:
        if _WATCHES.get(create_id) != generation:
            return say(f"create {create_id[:8]}: watch superseded")
        try:
            record = make_flow(create_id).advance()
        except Exception as exc:                       # a bad moment is a wait; the window ends it
            record = None
            say(f"create {create_id[:8]}: advance failed ({type(exc).__name__})")
        if record is not None:
            state = outcome(record)
            if state in ("green", "failed"):
                return _end(store, create_id, state, say)
            if _waits_on_prompt(record):
                return _end(store, create_id, "waiting on a named prompt; Resume once it is answered", say)
        if clock() >= deadline:
            return _end(store, create_id, f"window of {window_s} s ended while still waiting; Resume", say)
        sleep(tick_s)


def arm_watch(make_flow, store, create_id, say=_say, window_s=WATCH_WINDOW_S, tick_s=WATCH_TICK_S, sleep=time.sleep, clock=time.monotonic):
    """One finite thread that advances `create_id` while it waits on time. A newer arm for the same create supersedes the older one."""
    with _GUARD:
        generation = _WATCHES[create_id] = _WATCHES.get(create_id, 0) + 1
    with store.lock(create_id):                        # a new watch clears a prior "ended" so a resumed flow reads waiting, not paused
        record = store.load(create_id)
        if record is not None and record.get("watch"):
            record["watch"] = None
            store.save(record)
    thread = threading.Thread(target=_watch, args=(make_flow, store, create_id, generation, say, window_s, tick_s, sleep, clock),
                              name=f"create-watch-{create_id[:8]}", daemon=True)
    thread.start()
    return thread


def cancel_watch(create_id):
    """P46-12: supersede any running watch of `create_id` (it sees a newer generation and returns). Arms nothing."""
    with _GUARD:
        _WATCHES[create_id] = _WATCHES.get(create_id, 0) + 1


def rearm_all(make_flow, store, say=_say, **kwargs):
    """At daemon start: one watch per record still running or waiting (not paused, failed or green), bounded to the records on disk."""
    armed = []
    for create_id in store.ids():
        try:
            record = store.load(create_id)
            if record is not None and not record.get("discarding") and outcome(record) in ("running", "waiting"):
                armed.append(arm_watch(make_flow, store, create_id, say=say, **kwargs))
        except Exception as exc:                       # one bad record never stops the ones after it
            say(f"create {create_id[:8]}: not re-armed ({type(exc).__name__})")
    return armed
