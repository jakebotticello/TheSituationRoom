"""P46-1: the step bodies that wrap today's create calls (check, scaffold, registry, trust, task, boot, verify), and the table the flow runs.

`STEPS` is the ordered name -> Step table: every step the flow has is registered here, in room/create_flow.STEP_NAMES order. The git,
seats, remote, push and card bodies come from their own modules and register by one import and one entry. A record lists the
steps that have a body, so an unbuilt step is simply absent, and `verify` says which are missing: the flow cannot read green without them.

Echo keys never carry project_dir or room_home. A step's `reason` is the failing call's own text and may name a path.
"""
import json
import os
import pathlib
import re
import uuid

from . import canon, card_step, create_copy, create_flow, jsonstore, registry, room_tasks, roomconfig, roster_seed, scaffold_text, steward_link, switchboard_creds, worktrees
from .card_step import CardStep
from .create_flow import STEP_NAMES, Result, Step, StepError, done, failed, skipped, waiting
from .git_step import GitStep
from .guest_step import GuestStep
from .push_step import PushStep, destination, remote_head, step_call
from .remote_step import RemoteStep
from .scaffold_step import ScaffoldStep, wanted
from .seats_step import SeatsStep, oc_seat
from .trust_step import TrustStep

STAMP = "create.json"


def stamp_path(home):
    return pathlib.Path(home) / STAMP


def write_stamp(home, create_id):
    """The registry step's provenance stamp, in the room's home (empty when registry.create checked it, so registry.py's non-empty
    refusal is not met). Atomic, no secret."""
    jsonstore.write_atomic(stamp_path(home), {"create_id": create_id})


def write_marker(home, project):
    """P46-7: the room's worktrees marker, exactly {"sibling": true} (it names no path), then worktrees.root proves the sibling before the step
    may report done. A marker that cannot be proven is removed again, so a failed create never leaves a room whose every worktree judgment
    fails closed. WorktreeError (the proof) or OSError (the write)."""
    marker = pathlib.Path(home) / worktrees.SIBLING_MARKER
    jsonstore.write_atomic(marker, {"sibling": True})
    try:
        worktrees.root(project, home)
    except worktrees.WorktreeError:
        marker.unlink(missing_ok=True)
        raise


def read_stamp(home):
    """The create_id stamped in `home`, or None when there is no stamp or it does not read."""
    try:
        data = json.loads(stamp_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("create_id") if isinstance(data, dict) else None


class Check(Step):
    """The form's own rules, before any folder is built: `scaffold` is true, false or absent (any other value is a named 400, so a non-literal
    never builds a project), and the registry's display-name limit whenever the scaffold step will run (scaffold_step.wanted, the same
    decision the step makes)."""
    name = "check"

    def prepare(self, ctx):
        if "scaffold" in ctx.form and type(ctx.form["scaffold"]) is not bool:      # key presence, not `is not None`: an explicit null is refused too; not `in (True, False)`: 1 and 0 equal them
            raise StepError(400, "scaffold must be true or false")
        if "oc_vendor" in ctx.form and not (type(ctx.form["oc_vendor"]) is str and ctx.form["oc_vendor"] in roster_seed.OC_VENDORS):
            raise StepError(400, f"oc_vendor must be one of {list(roster_seed.OC_VENDORS)}")      # first step: a bad value builds nothing, null included
        if wanted(ctx.form):
            try:
                registry.valid_display_name(ctx.form["display_name"])
            except ValueError as exc:
                raise StepError(400, str(exc)) from None
        return done({"checked": True})


class Registry(Step):
    """registry.create, then the stamp, the worktrees marker and the roster seed. Provenance is the stamp, never a bare project_dir+arc match."""
    name = "registry"
    FIELDS = ("display_name", "project_dir", "canon_foundation", "arc")

    def prepare(self, ctx):
        kwargs = {key: ctx.form[key] for key in self.FIELDS if key in ctx.form}
        if self._scaffolded(ctx) and not kwargs.get("canon_foundation"):       # P46-2: the room's first anchor serves the project's own foundation
            kwargs["canon_foundation"] = os.path.join(kwargs["project_dir"], "canon", "foundation")
        adopted = (self._scaffolded(ctx) or {}).get("group")      # a folder that was already a canon group: its name, not the folder's, seeds the room id
        if adopted and kwargs.get("arc") is None and adopted != scaffold_text.slug(pathlib.Path(kwargs["project_dir"]).name):
            kwargs["base"] = adopted          # registry.create's generated-id base: arc stays None, so its one-room-per-folder refusal still runs
        roster = ctx.form.get("roster", list(roster_seed.DEFAULT_ROSTER))               # P46-3: omitted = the default team, [] = the OC alone
        grants = ctx.form.get("desk_grants", [])                                        # Owner D2: the DESK's Configs and Delete grants, as the form's boxes chose; omitted = none
        project = kwargs.get("project_dir")
        vendor = {key: ctx.form[key] for key in ("oc_vendor", "oc_model") if key in ctx.form}      # only a form that names one: an ordinary create's intent is as it was (oc_model is the bundled preview's, no route takes it)
        try:                                                  # a bad roster is refused here, before the row exists; registry.create refuses a relative or absent folder itself
            if isinstance(project, str) and os.path.isabs(project):
                if isinstance(roster, list) and len(roster) >= roster_seed.MAX_SEATS:           # the OC is a seat: refuse before build()'s unbounded name search
                    raise roomconfig.RoomConfigError(f"roster: at most {roster_seed.MAX_SEATS - 1} seats beside the OC")
                chairs = roster_seed.build(project, roster, roomconfig.current(), grants, **vendor)
                if os.path.isdir(project):
                    roster_seed.check(chairs, project, roomconfig.current())
        except roomconfig.RoomConfigError as exc:
            raise StepError(400, str(exc)) from None
        return {"kwargs": kwargs, "roster": list(roster), "grants": list(grants), **vendor}

    def _scaffolded(self, ctx):
        """The scaffold step's applied record, or its echo when it ended `kept` before an apply; None when it did not finish or was skipped."""
        prior = ctx.prior("scaffold") or {}
        return (prior.get("applied") or prior.get("echo") or None) if prior.get("state") in ("done", "kept") else None

    def apply(self, ctx, intent):
        notes = []                                     # P46-6: registry.create names a retired room home it reused, path-free
        try:
            entry = registry.create(**intent["kwargs"], notes=notes)
        except (ValueError, OSError) as exc:
            made = self._scaffolded(ctx)
            if made:
                raise StepError(409, f"the project was scaffolded (canon group {made['group']!r}: {made['canon_group']}) but no room "
                                     f"was registered: {exc}. Nothing was cleaned up; fix that and create the room on the existing "
                                     f"folder without scaffold") from None
            raise StepError(400 if isinstance(exc, ValueError) else 500,
                            str(exc) if isinstance(exc, ValueError) else f"room registry was not written: {exc}") from None
        applied = {"room_id": entry["id"], "entry": entry, "stamped": False, "marked": False, "reused": notes}
        try:
            write_stamp(entry["room_home"], ctx.create_id)
            applied["stamped"] = True
        except OSError as exc:                         # the row exists: record it, and let the verdict name the gap
            applied["stamp_error"] = type(exc).__name__
        try:                                           # P46-7: a Create-made room keeps its builder worktrees on the one proven sibling root
            write_marker(entry["room_home"], entry["project_dir"])
            applied["marked"] = True
        except (worktrees.WorktreeError, OSError) as exc:
            applied["marker_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        try:                                           # P46-3: the room's seats, read back through roster_seed.load before write() answers
            cfg, project = roomconfig.current(), entry["project_dir"]
            chairs = roster_seed.build(project, intent.get("roster", list(roster_seed.DEFAULT_ROSTER)), cfg, intent.get("grants", []),
                                       intent.get("oc_vendor"), intent.get("oc_model"))
            applied["roster_sha"], applied["seats"] = roster_seed.write(entry["room_home"], chairs, project, cfg), list(chairs)
        except (roomconfig.RoomConfigError, OSError) as exc:
            applied["roster_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        return applied

    def _rows(self, intent):
        kwargs = intent["kwargs"]
        return [row for row in registry.load().values()
                if registry.same_path(row["project_dir"], kwargs["project_dir"]) and kwargs.get("arc") in (None, row["arc"])]

    def readback(self, ctx, intent):
        return {"rows": [{"id": row["id"], "home": row["room_home"], "stamp": read_stamp(row["room_home"])} for row in self._rows(intent)]}

    def provenance(self, ctx, intent, observed):
        rows = observed["rows"]
        if not rows:
            return "none"
        return "ours" if len(rows) == 1 and rows[0]["stamp"] == ctx.create_id else "foreign"

    def adopted(self, ctx, intent, observed):
        """The one row there is, with its stamp as it reads: an explicit adopt of an unrelated room never claims a stamp it does not have."""
        rows = self._rows(intent)
        stamped = read_stamp(rows[0]["room_home"]) == ctx.create_id if len(rows) == 1 else False
        return {"room_id": rows[0]["id"], "entry": rows[0], "stamped": stamped, "foreign": not stamped,
                **self._marker(rows[0]), **self._seed(intent, rows[0])} if len(rows) == 1 else {}

    def _marker(self, entry):
        """{marked: True} only when the marker is there AND worktrees.root proves it (exact content, no link, the sibling overlaps nothing): presence
        alone is not a healthy root. Otherwise {marked: False, marker_error}; nothing is rewritten."""
        try:
            if worktrees.marked(entry["room_home"]):
                worktrees.root(entry["project_dir"], entry["room_home"])
                return {"marked": True}
            return {"marked": False, "marker_error": f"{worktrees.SIBLING_MARKER} is not there"}
        except (worktrees.WorktreeError, OSError) as exc:
            return {"marked": False, "marker_error": f"{type(exc).__name__}: {str(exc)[:200]}"}

    def _seed(self, intent, entry):
        """The seed already in the room's home, when it loads and equals what this roster builds: {roster_sha, seats}, else {} (the verdict names it)."""
        try:
            cfg, project = roomconfig.current(), entry["project_dir"]
            chairs = roster_seed.load(entry["room_home"], project, cfg)
            if chairs is None or chairs != roster_seed.build(project, intent.get("roster", list(roster_seed.DEFAULT_ROSTER)), cfg, intent.get("grants", []),
                                                             intent.get("oc_vendor"), intent.get("oc_model")):
                return {}
            return {"roster_sha": jsonstore.file_sha256(pathlib.Path(entry["room_home"]) / roster_seed.SEED_FILE), "seats": list(chairs)}
        except (roomconfig.RoomConfigError, OSError):
            return {}

    def verdict(self, ctx, intent, applied, observed):
        if not applied.get("room_id"):
            return failed("no registry row is provably this create's; nothing was adopted")
        foreign = ctx.adopt and applied.get("foreign")      # only an explicit adopt of a row this create did not stamp; a row apply made itself is never foreign
        if not applied.get("stamped") and not foreign and not any(r["stamp"] == ctx.create_id for r in observed.get("rows", [])):
            return failed("the room was registered but its create stamp was not written"
                          + (f" ({applied['stamp_error']})" if applied.get("stamp_error") else "")
                          + "; Resume with adopt only after checking the row")
        if not applied.get("marked") and not foreign:         # an unmarked room puts its builders back under _scratch/wt; only a foreign adopt skips this, never this create's own row
            return failed("the room was registered but its worktrees marker is not proven"
                          + (f" ({applied['marker_error']})" if applied.get("marker_error") else "")
                          + "; nothing was cleaned up, so its builders would not get the sibling worktrees root")
        if not applied.get("roster_sha"):
            return failed("the room was registered but its roster seed is not there"
                          + (f" ({applied['roster_error']})" if applied.get("roster_error") else "")
                          + "; nothing was cleaned up, so the seats step has nothing to start")
        entry = applied["entry"]
        return done({"room_id": entry["id"], "port": entry["port"], "arc": entry["arc"]})


class Task(Step):
    """room_tasks.ensure_task, then room_tasks.launch: both idempotent (the ps1 refuses a second Start of a Running task), so a rerun is safe.
    The task's own triggers (a tick up to 5 min away) would start the room late; launch asks the Scheduler now and returns. Its word
    (launch requested, already running, in progress) is what the Scheduler was asked or found, never proof the daemon is up: Boot's readback
    of the credentials and link is the only claim of that. A launch that fails fails the step by name and a Resume retries it."""
    name = "task"

    def prepare(self, ctx):
        if ctx.form.get("start_now", True) is not True:        # only a literal true (or no key) starts the room, the way Scaffold reads scaffold
            return waiting("paused: start-now is off; Resume to ensure the room's task and start it")
        return {"room_id": ctx.room_id}

    def apply(self, ctx, intent):
        room_tasks.ensure_task(intent["room_id"])
        return {"ensured": True, "launch": room_tasks.launch(intent["room_id"])["launch"]}

    def verdict(self, ctx, intent, applied, observed):
        return done({"task": "ensured", **({"launch": applied["launch"]} if "launch" in applied else {})})      # a record saved before launch existed has none


EPOCH = uuid.uuid4().hex        # this process: a boot watcher armed under another epoch died with its process
_BOOT = {"arm": None}


def set_boot_arm(arm):
    """The server's boot watcher, as a zero-argument call that answers True when it armed. Every entry point that can run the boot step
    (create, resume, the switchboard's start for a cold watch) sets it first: the step has no server of its own."""
    _BOOT["arm"] = arm


def credential_pairs(room_id):
    """[(role, the room's copy, the switchboard's copy)] of one registered room's two credential pairs (outbound, delivery)."""
    return [(role, mine, theirs) for role, _, mine, theirs in switchboard_creds.Store()._pairs(room_id)]


class Boot(Step):
    """orch#152 as a step: the task starts the room without run_lifecycle, so the finite boot watcher (credential_watch.arm_boot) must issue
    its credentials and Steward link. Done only on the readback: both credential pairs are valid and equal (the test the issuing pass
    itself applies) AND the link is whole (Links.paired), never because the watcher was armed: ensure_fleet can skip a pair and still
    pair the link. A watcher armed by another process, one that would not arm, or a person's Resume arms again once, so a restart or a
    lapsed 600 s window recovers without a live watcher being superseded every tick."""
    name = "boot"

    def prepare(self, ctx):
        return {"room_id": ctx.room_id}

    def apply(self, ctx, intent):
        arm = _BOOT["arm"]
        return {"armed": bool(arm and arm()), "epoch": EPOCH}

    def readback(self, ctx, intent):
        try:
            missing, bad = [], []              # P54-5: a copy that is not there yet is a normal wait; "not valid" is for copies that are both there and do not match
            for role, mine, theirs in credential_pairs(intent["room_id"]):
                if not (os.path.exists(mine) and os.path.exists(theirs)):
                    missing.append(role)
                elif (held := switchboard_creds.read_token(mine)) is None or held != switchboard_creds.read_token(theirs):
                    bad.append(role)
            return {"linked": steward_link.Links().paired(intent["room_id"]), "pairs_not_valid": bad, "pairs_missing": missing}
        except Exception as exc:
            return {"unknown": type(exc).__name__}

    def verdict(self, ctx, intent, applied, observed):
        if observed.get("linked") is True and not observed.get("pairs_not_valid") and not observed.get("pairs_missing"):
            return done({"link": "whole", "credentials": "both pairs valid"})
        why = (f"the link or credentials could not be read ({observed['unknown']})" if "unknown" in observed
               else f"the credential pair is not valid and matching: {', '.join(observed['pairs_not_valid'])}" if observed.get("pairs_not_valid")
               else create_copy.BOOT_NOT_ISSUED)
        if not applied.get("armed") or applied.get("epoch") != EPOCH or ctx.resume:
            return Result("waiting", f"{why}; the boot watcher is being armed", None, None, True)
        return waiting(why)


SHA256 = re.compile(r"[0-9a-f]{64}")


def _foundation(room_id):
    """-> ({doc name: sha256}, None) of the new room's configured foundation folder, or (None, why). Empty is unknown, never a pass."""
    try:
        folder = registry.get(room_id)["canon_foundation"]
    except (KeyError, registry.RegistryError):
        return None, "the room is not in the registry"
    if not folder:
        return None, "the room has no canon foundation folder"
    try:
        return {name: canon.read_doc(os.path.join(folder, name))["sha256"] for name in canon._mds(folder, "foundation")}, None
    except (canon.CanonError, OSError):
        return None, "the foundation folder or one of its docs could not be read"


def _steward_data(room_id, endpoint, body=None):
    """-> (the `data` object of the new room's Steward answer, None), or (None, why). A room that did not answer is unknown, never failed."""
    try:
        status, answer, _ = steward_link.call(room_id, endpoint, body)
    except steward_link.StewardLinkError as exc:
        return None, f"the new room did not answer ({exc.kind})"
    data = answer.get("data") if isinstance(answer, dict) else None
    return (data, None) if status == 200 and isinstance(data, dict) else (None, f"the new room answered {status} without data")


def _compare_docs(wanted, docs):
    """-> ([names whose manifest digest differs from the file's], [why a doc is unproved]) for `wanted` {name: sha256} against the manifest's
    docs (a list of {name, mode, sha256}; anything else is no docs)."""
    named = {}
    for doc in docs if isinstance(docs, list) else ():
        if isinstance(doc, dict):
            named.setdefault(doc.get("name"), []).append(doc)
    mismatch, unproved = [], []
    for name, sha in wanted.items():
        got = named.get(name, [])
        if len(got) != 1:
            unproved.append(f"{name} {'is not in the manifest' if not got else 'is listed twice'}")
        elif got[0].get("mode") != "read":
            unproved.append(f"{name} is not a read doc")
        elif not (isinstance(got[0].get("sha256"), str) and SHA256.fullmatch(got[0]["sha256"])):
            unproved.append(f"{name} has no digest")
        elif got[0]["sha256"] != sha:
            mismatch.append(name)
    return mismatch, unproved


def first_anchor(room_id, state, why_state):
    """The first accepted boot manifest of the new room's OC against its configured foundation. `state` is the room's own `state` answer, or
    None with `why_state`. -> {"mismatch": [names], "unproved": [why], "docs": n, "generation": g}: a digest that differs is a mismatch; a
    missing, duplicate, non-read or digest-less doc, a manifest that is not the booted current generation of the OC, or any unreadable side
    is unproved."""
    wanted, why = _foundation(room_id)
    if wanted is None:
        return {"unproved": [why]}
    read, why = _steward_data(room_id, "read", {"kind": "anchor", "params": {}})
    if read is None:
        return {"unproved": [why]}
    if state is None:
        return {"unproved": [why_state]}
    if read.get("unknown"):
        return {"unproved": [f"the OC has no readable boot manifest: {str(read['unknown'])[:120]}"]}
    seating = state.get("seating")
    seat = [row for row in seating if isinstance(row, dict) and row.get("chair") == read.get("chair")] if isinstance(seating, list) else []
    if len(seat) != 1 or "OC" not in (seat[0].get("roles") or ()) or seat[0].get("generation") != read.get("generation") or seat[0].get("booted") is not True:
        return {"unproved": ["the manifest is not the booted current generation of the room's OC"]}
    mismatch, unproved = _compare_docs(wanted, read.get("docs"))
    return {"mismatch": mismatch, "unproved": unproved, "docs": len(wanted), "generation": read["generation"]}


def _seats_unproved(seats, state, why_state):
    """([why], [seat]): why the seeded `seats` (the registry step's applied list) keep Verify from green, [] when they do not, and the seeded seats
    not booted now that do not gate. G121: when the room's seat list shows exactly one seeded OC, only the OC gates (seats_step.oc_seat); with no
    single OC every seat gates."""
    if not (isinstance(seats, list) and seats):
        return ["the registry step recorded no seats"], []
    if state is None:
        return [why_state], []
    rows = state.get("seating")
    if not isinstance(rows, list):
        return ["the room's seat list is not readable"], []
    booted = {row.get("chair") for row in rows if isinstance(row, dict) and row.get("booted") is True}
    gone, oc = [seat for seat in seats if seat not in booted], oc_seat(seats, rows)
    gate = gone if oc is None else [seat for seat in gone if seat == oc]
    return ([f"seats not booted: {', '.join(gate)}"] if gate else []), [seat for seat in gone if seat not in gate]


class Verify(Step):
    """The record part, then the live clauses, read again on every poll. A step with no body yet, or one not final, keeps the flow from green
    and is named. Clause 1 is the first anchor: every doc of the new room's configured foundation appears, as the same name, mode `read` and
    digest, in the accepted boot manifest of the OC's current generation, and that OC is booted. (The first accepted boot manifest, not a
    later re-anchor.) Clause 2: every seat the registry step seeded is booted now, or, when the room's seat list shows exactly one seeded OC, the OC is
    (the others are named in the echo, G121). Clause 3: the starter anchor card reads `reviewed` (a card
    whose sources moved is stale, never green), or the card step ended on its no-reviewer skip (card_step.NO_REVIEWER, no other skip).Clause 4, when the push step ran (not skipped): the remote head of main equals the oid the
    push step accepted (its intent's tip, else its echo's: a kept "already pushed" has no intent), or has moved on since: the push step proved
    the accepted oid itself, so a different head passes and the echo says "moved from <accepted> to <head>", and no present equality is claimed
    (revw 1003429). A remote with no head, or a refused read, fails by name; an unreadable one waits. A named digest mismatch fails;
    anything else not proved, an unreadable or unanswering room included, waits and is named, never green. The check reads no BOOT.md stamp:
    a kept BOOT.md carries none."""
    name = "verify"

    def __init__(self, call=step_call):
        self.call = call

    def _remote(self, ctx):
        """Clause 4's read: None when the push step did not run (no row, or skipped), else {status, oid, reason, accepted}."""
        push = ctx.prior("push")
        if push is None or push["state"] == "skipped":
            return None
        accepted = (push.get("intent") or {}).get("tip") or (push.get("echo") or {}).get("tip")
        if not accepted:
            return {"status": "unproved", "oid": None, "reason": "the remote head is not proved: the push step recorded no accepted oid", "accepted": None}
        owner, repo = destination(ctx.form)
        return {**remote_head(self.call, ctx.room_id, owner, repo), "accepted": accepted}

    def prepare(self, ctx):
        present = {step["step"]: step["state"] for step in ctx.record["steps"]}
        missing = [name for name in STEP_NAMES if name != "verify" and name not in present]
        open_ = [name for name, state in present.items() if name != "verify" and state not in create_flow.FINAL]
        if missing or open_:
            return waiting("not green: "
                           + "; ".join(part for part in (f"steps with no body yet: {', '.join(missing)}" if missing else "",
                                                         f"steps not finished: {', '.join(open_)}" if open_ else "") if part))
        if not ctx.room_id:
            return waiting("not green: no room is registered yet")
        return {"room_id": ctx.room_id}

    def readback(self, ctx, intent):
        state, why = _steward_data(intent["room_id"], "state")
        seats = ((ctx.prior("registry") or {}).get("applied") or {}).get("seats")
        unproved, others = _seats_unproved(seats, state, why)
        return {"anchor": first_anchor(intent["room_id"], state, why), "seats": unproved, "others": others,
                "card": card_step.state_of(ctx.record), "remote": self._remote(ctx)}

    def verdict(self, ctx, intent, applied, observed):
        anchor, seats, card, remote = observed["anchor"], observed["seats"], observed["card"], observed["remote"]
        if anchor.get("mismatch"):
            return failed(f"the first anchor's digest differs from the foundation file on disk for: {', '.join(anchor['mismatch'])}; "
                          "the file changed after the OC booted, or the OC has not booted on it. Resume once the OC has re-booted")
        if remote and remote["status"] == "refused":
            return failed(f"the remote head read was refused: {remote['reason']}")
        if remote and remote["status"] == "absent":
            return failed(f"remote main has no head, but the push step accepted {remote['accepted'][:12]}; Resume reads it again")
        open_ = [*(f"the first anchor is not proved: {why}" for why in anchor.get("unproved", ())), *seats,
                 *([f"card: {card}"] if card not in ("reviewed", card_step.NO_REVIEWER) else []),
                 *([f"the remote head could not be read: {remote['reason']}"] if remote and remote["status"] in ("failed", "unknown") else []),
                 *([remote["reason"]] if remote and remote["status"] == "unproved" else [])]
        if open_:
            return waiting(f"not green: {'; '.join(open_)}")
        return done({"first_anchor": "proved", "docs": anchor["docs"], "oc_generation": anchor["generation"],
                     "seats": f"OC booted; not booted: {', '.join(observed['others'])}" if observed["others"] else "booted", "card": card,
                     **({"remote": ("head is the accepted oid" if remote["oid"] == remote["accepted"]
                                    else f"remote main moved from {remote['accepted'][:12]} to {remote['oid'][:12]}")} if remote else {})})


GIT_KEYS = ("git_name", "git_email", "owner", "repo")


class Git(GitStep):
    """The git step is opt-in the way scaffold is: a form that names none of its keys skips it, so a create without a repo is today's create.
    A form that names some but not all is the step's own named refusal, answered 409 like the scaffold's."""

    def prepare(self, ctx):
        if not any(key in ctx.form for key in GIT_KEYS):
            return skipped("the form names no git settings")
        got = super().prepare(ctx)
        return failed(got.reason, {"status": 409}) if isinstance(got, Result) and got.state == "failed" else got


def _table():
    table = {step.name: step for step in (Check(), ScaffoldStep(), Git(), Registry(), TrustStep(), Task(), Boot(), SeatsStep(), GuestStep(), RemoteStep(),
                                          PushStep(), CardStep(), Verify())}
    return {name: table[name] for name in STEP_NAMES if name in table}


STEPS = _table()
STORE = create_flow.Store()


def new_flow(form, store=None, steps=None):
    """A fresh pending record for `form`, listing the steps that have a body, and the Flow over it."""
    store, steps = store or STORE, steps or STEPS
    record = create_flow.new_record(store, form, list(steps))
    return create_flow.Flow(store, steps, record["create_id"])


def flow_for(create_id, store=None, steps=None):
    return create_flow.Flow(store or STORE, steps or STEPS, create_id)
