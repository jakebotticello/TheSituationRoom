"""P23-5 (The_Steward.md; plan _scratch/engi7/p23_5_plan.md rev 4.1): a room seats a missing required role when the Steward asks.

    out = steward_seat.seat(seats, once, record, receipt_id, role, fresh=False)
    out = steward_seat.recover(seats, once, record, receipt_id, caller)      the Steward room's own OC, asked by a linked room
    out = steward_seat.stop_oc(seats, once, record, receipt_id, generation)  orch#260: stop the OC seat, nothing started
    out = steward_seat.act(seats, once, record, receipt_id, name, op, **args)  P37-21: start|stop|recover one named managed seat

Target side only. The routes that authenticate the Steward (steward_link.require) and bind `once`/`record` to the room log
(steward_link.once / record_outcome with its log and store) are wired in server.py: /api/steward/seat_missing_role,
/api/steward/stop_oc and the recover route. The caller names a role and a receipt id (seat; plus an optional boolean `fresh`, OC
only, for a new conversation instead of the saved one, and since P37-19 an optional `vendor` with its `models`) or a generation
(stop_oc) and nothing else: the seat's tree, name and permissions come from DEFAULTS, _next_name and roles.toml, never the request,
and so does its vendor unless the caller names one (checked by the room's own catalog and REV/OC cross-model rule).

One receipt id is one action. once() records the intent before anything moves; the outcome is recorded after. A repeat
returns the recorded result, a repeat with no outcome yet is a 409 pending, and nothing ever re-executes.

Outcomes: seated (added and started), started (an existing vacant holder), recovered (every holder occupied and one proved
dead: released on the room's own proof, then started, resuming its session when it has one), refused (raised as a SeatError,
its reason recorded), and the partials "added, not started" and "released, not started": the save or the release succeeded
and the spawn did not, so the seat is kept (the released one now vacant) and named for recovery, never removed. The receipt records seated, started and partial as ok and a refusal as refused; the detail is
compact JSON that fits record_outcome's 200 characters before it truncates anything.

stop_oc's outcomes are stopping and abandoned (a spawn in flight was abandoned), and both are ACCEPTANCE only: the stop's proof is the
room log's later occupant_stop_result, which an abandoned flight may not produce. Its refusals are recorded as refused like a seat's.
"""
import json

from . import config, roomconfig, steward, steward_link
from .occupancy import BadGeneration, Refused, Stale
from .seatreg import STEWARD, STEWARD_ROLES, SeatError, scoped_holders

ACTION = "seat_missing_role"
RECOVER_ACTION = "recover_steward_oc"
REQUIRED = STEWARD_ROLES
# vendor and tree per role; no models key, so the catalog default resolves; arc omitted, so the room's own
DEFAULTS = {"OC": {"vendor": "claude", "tree": "own"}, "DESK": {"vendor": "claude", "tree": "project"},
            "VAL": {"vendor": "claude", "tree": "own"}}
BY = STEWARD
SEATED, STARTED, PARTIAL, REFUSED = "seated", "started", "added, not started", "refused"
RECOVERED, RELEASED = "recovered", "released, not started"
TARGETED, RECONFIGURED = "targeted", "reconfigured, not started"       # P37-19: a live OC ordered to hand off; a vacant seat switched but not started
OUTCOMES = (SEATED, STARTED, RECOVERED, PARTIAL, RELEASED, REFUSED, TARGETED, RECONFIGURED)
VENDORS = ("claude", "codex")
STOP_ACTION = "stop_oc"
STOPPING, ABANDONED = "stopping", "abandoned"
STOP_OUTCOMES = (STOPPING, ABANDONED, REFUSED)


def exempt(role):
    """The steward room is Desk-less on purpose (steward.py): DESK is never missing there."""
    return role == "DESK" and steward.is_steward_room()


def missing(cfg=None):
    """The required roles this room has no holder for. DESK is room-wide (another arc's DESK means it is not missing); OC
    and VAL count on this room's own arc only."""
    cfg = cfg or roomconfig.current()
    return [role for role in REQUIRED if not exempt(role) and not scoped_holders(cfg, role)]


def _recorded(receipt_id, recorded, outcomes=OUTCOMES):
    """A repeat: the recorded result, a recorded refusal raised again, or a named unknown. Never a rerun."""
    try:
        out = json.loads(recorded["detail"])
        if not (isinstance(out, dict) and out.get("outcome") in outcomes):
            raise ValueError(out)
    except (TypeError, KeyError, ValueError):
        return {"outcome": "unknown", "receipt": receipt_id, "repeat": True,
                "reason": "this receipt's result was recorded but cannot be read; nothing was re-run"}
    if out["outcome"] == REFUSED:
        raise SeatError(409, f"refused (receipt {receipt_id[:8]}, recorded): {out.get('reason')}")
    return {**out, "receipt": receipt_id, "repeat": True}


def _check_receipt(receipt_id):
    if not (isinstance(receipt_id, str) and steward_link.RECEIPT_ID.fullmatch(receipt_id)):
        raise SeatError(400, "the receipt id is 32 lowercase hex")


def _admit(once, receipt_id, action, target, body, outcomes=OUTCOMES):
    """Record the intent. -> None when the caller may act, or a repeat's recorded answer; a pending or changed receipt raises.
    `body` is what the receipt is bound to: a changed choice in it refuses (a seat ask adds `fresh` only when true, so a default
    ask hashes as before). `outcomes` are the words a recorded result may carry."""
    state, recorded = once(receipt_id, action, steward_link.action_sha(action, target, body))
    if state == steward_link.SAME_DONE:
        return _recorded(receipt_id, recorded, outcomes)
    if state == steward_link.PENDING:
        raise SeatError(409, f"pending: receipt {receipt_id[:8]} has an intent and no outcome; nothing is re-run")
    if state == steward_link.CHANGED:
        raise SeatError(409, f"refused: receipt {receipt_id[:8]} was used for another action")
    return None


def _pick(vendor, models):
    """P37-19: the vendor and models a caller named -> the receipt-bound fragment ({} when none), or a 400 by name."""
    if vendor is None:
        if models is not None:
            raise SeatError(400, "models needs a vendor")
        return {}
    if vendor not in VENDORS:
        raise SeatError(400, f"vendor is one of {list(VENDORS)}, got {vendor!r}")
    if models is not None and (not isinstance(models, dict) or set(models) - {vendor}
                               or not all(isinstance(m, str) and m for m in models.values())):
        raise SeatError(400, "models is {vendor: model id}, for the selected vendor only")
    return {"vendor": vendor, **({"models": models} if models is not None else {})}


def seat(seats, once, record, receipt_id, role, fresh=False, vendor=None, models=None, reqs=None):
    """-> the outcome {outcome, seat, receipt[, reason][, receipt_error]}. Raises SeatError: 400 for a bad receipt id, a role
    outside REQUIRED or `fresh` for a role other than OC, 409 for the Desk-less exemption, an occupied holder, a pending or changed
    receipt, or a recorded refusal. `fresh` (OC only) starts the seat on a new conversation, never its saved one; a vacant start and
    a dead-proof recovery both honor it. `once(receipt_id, action, sha)` -> (state, {outcome, detail}|None); `record(receipt_id, outcome, detail)`.
    `vendor`/`models` (P37-19): a missing seat is added on them, a vacant or proved-dead holder is switched to them and started fresh,
    a LIVE OC gets a pending target so its own handoff boots the successor there (outcome targeted, acceptance only; `reqs` is the
    request service), a live DESK/VAL is refused. The answer repeats the vendor. Nothing named = the behavior before."""
    _check_receipt(receipt_id)
    role = roomconfig.role_key(role)
    if role not in REQUIRED:
        raise SeatError(400, f"{role!r} is not a role the Steward seats; it seats {list(REQUIRED)}")
    if fresh and role != "OC":
        raise SeatError(400, "fresh applies to the OC seat only")
    pick = _pick(vendor, models)
    if exempt(role):
        raise SeatError(409, "Desk-less room: the steward room has no DESK by design")
    if (repeat := _admit(once, receipt_id, ACTION, config.PROJECT,
                                   {"role": role, **({"fresh": True} if fresh else {}), **pick})) is not None:
        return repeat
    held = scoped_holders(roomconfig.current(), role)
    if held and all(seats.occupancy.vacancy(name) for name in held):       # every holder occupied: only a dead one can be recovered
        if not pick:
            return _recovered(seats, record, receipt_id, role, held, fresh)
        if len(held) != 1:
            _refuse(record, receipt_id, f"{role} has {len(held)} holders ({', '.join(held)}); a vendor or model pick needs exactly one")
        if seats.occupancy.recovery(held[0])["blocked"] is None:            # proved dead: released, switched if the pick changes it, started
            _standing_target(reqs, record, receipt_id, held[0])             # any pick supersedes the Steward's standing target, changed or not
            return _recovered(seats, record, receipt_id, role, held, fresh or _changes(pick, held[0]), pick)   # fresh only for a change
        if role != "OC":
            _refuse(record, receipt_id, f"{role} is occupied by {held[0]} and not proved dead: a vendor or model pick applies to a vacant or "
                                        "proved-dead seat, or one live OC")
        return _targeted(seats, reqs, record, receipt_id, held[0], pick)
    try:
        action, name = seats.seat_missing(role, {"roles": [role], **DEFAULTS[role], **pick}, BY)
    except SeatError as e:
        _record(record, receipt_id, "refused", steward_link.detail(outcome=REFUSED, reason=e.detail))
        raise
    if action == "start" and pick:
        _standing_target(reqs, record, receipt_id, name)
    changed, bad = (False, None) if action == "add" else _reconfigure(seats, name, pick)
    if bad is not None:
        _refuse(record, receipt_id, f"{name} not changed: {bad}")
    reason, how = _start(seats, name, role, fresh=fresh or changed)
    if reason is None:
        out = {"outcome": SEATED if action == "add" else STARTED, "seat": name}
        if role == "OC":
            out["how"] = how
    elif action == "add":
        out = {"outcome": PARTIAL, "seat": name, "reason": reason}
    elif changed:
        out = {"outcome": RECONFIGURED, "seat": name, "reason": reason}
    else:
        _record(record, receipt_id, "refused", steward_link.detail(outcome=REFUSED, reason=f"{name} not started: {reason}"))
        raise SeatError(409, f"{name} not started: {reason}")
    out.update({"vendor": vendor} if vendor else {})
    error = _record(record, receipt_id, "ok", steward_link.detail(**out))
    return {**out, "receipt": receipt_id, **({"receipt_error": error} if error else {})}


def recover(seats, once, record, receipt_id, caller):
    """orch#138 case 1, on the steward room: a linked room `caller` (named by its credential, never the body) asks to recover this room's OC
    seat. EXISTING SEAT ONLY: exactly one OC holder is required before anything moves, so seat_missing (which can add) is never reached.
    A vacant holder is started; an occupied one is recovered only on the room's own dead proof (_recovered); a live, unreadable or changing
    holder stays as it is. The receipt is bound to `caller`, so another room cannot replay it. Outcome and errors as for seat()."""
    _check_receipt(receipt_id)
    if (repeat := _admit(once, receipt_id, RECOVER_ACTION, caller, {"role": "OC"})) is not None:
        return repeat
    held = scoped_holders(roomconfig.current(), "OC")
    if len(held) != 1:
        _refuse(record, receipt_id, f"OC has {len(held)} holders" + (f" ({', '.join(held)})" if held else "")
                + "; recovery needs exactly one existing seat, and it never adds one")
    if all(seats.occupancy.vacancy(name) for name in held):
        return _recovered(seats, record, receipt_id, "OC", held)
    reason, how = _start(seats, held[0], "OC")
    if reason is not None:
        _refuse(record, receipt_id, f"{held[0]} not started: {reason}")
    out = {"outcome": STARTED, "seat": held[0], "how": how}
    error = _record(record, receipt_id, "ok", steward_link.detail(**out))
    return {**out, "receipt": receipt_id, **({"receipt_error": error} if error else {})}


def stop_oc(seats, once, record, receipt_id, generation):
    """orch#260 (G80): the Steward asks this room to STOP its OC seat, no spawn, resume or start. The same fence as the owner's cockpit Stop:
    exactly one OC holder, bound again under the chair's lock (`guard`), and the named generation held by `exact_current`, so a stale ask
    can never stop a successor; an open handoff refuses; only the process the room recorded for that generation is stopped. A spawn in
    flight at the named generation is abandoned, as the cockpit does (the stuck-spawn case), and reported as `abandoned`.
    -> {outcome, seat, generation, stopping, abandoned, receipt[, receipt_error]}. `stopping` is the generation the stop returned and
    `abandoned` the flight's, or None. Both outcomes are ACCEPTANCE: the stop's proof is the log's later occupant_stop_result, which
    follows a stop of a recorded process and may not follow an abandoned flight. Raises SeatError: 400 for a bad receipt id or a
    generation that is not a whole number, 409 for a pending or changed receipt, a recorded refusal, or any refusal of the stop,
    recorded on the receipt."""
    _check_receipt(receipt_id)
    if type(generation) is not int:
        raise SeatError(400, f"generation must be a whole number, got {generation!r}")
    if (repeat := _admit(once, receipt_id, STOP_ACTION, config.PROJECT, {"generation": generation}, STOP_OUTCOMES)) is not None:
        return repeat
    held = scoped_holders(roomconfig.current(), "OC")
    if len(held) != 1:
        _refuse(record, receipt_id, f"OC has {len(held)} holders" + (f" ({', '.join(held)})" if held else "")
                + "; a stop needs exactly one")
    name = held[0]

    def guard():
        if scoped_holders(roomconfig.current(), "OC") != (name,):
            raise SeatError(409, "the OC holders changed before the stop; nothing was stopped")
        if seats.occupancy.stopping(name):          # a stopping occupant plus a flight would answer stopping=abandoned=the flight's (revw 797488)
            raise SeatError(409, f"{name} is already stopping; nothing was stopped")
    try:
        stopped = seats.occupancy.stop(name, generation, exact_current=True, protect_handoff=True, guard=guard)
    except (Refused, Stale, BadGeneration, SeatError) as e:
        _refuse(record, receipt_id, f"{name}: {getattr(e, 'detail', e)}")
    abandoned = stopped.get("abandoned")
    out = {"outcome": ABANDONED if abandoned is not None else STOPPING, "seat": name, "generation": generation,
           "stopping": stopped.get("stopping"), "abandoned": abandoned}
    error = _record(record, receipt_id, "ok", steward_link.detail(**out))
    return {**out, "receipt": receipt_id, **({"receipt_error": error} if error else {})}


SEAT_OP_ACTION = "seat_op"
RENAMED = "renamed"
QUEUED = "queued"          # G113: a rename oc -> orch with at_boot is a request the room's next boot applies, never `renamed`
SEAT_OPS = {"start": ("resume", "terminal"), "stop": ("generation", "force"), "recover": ("generation", "action"),
            "rename": ("to", "at_boot")}     # op -> its own keys
SEAT_OP_OUTCOMES = (STARTED, STOPPING, RECOVERED, RENAMED, QUEUED, REFUSED)
SEAT_OP_WORD = {"start": STARTED, "stop": STOPPING, "recover": RECOVERED, "rename": RENAMED}


def outcome_word(op, args):
    """The outcome word of a seat op: its own (SEAT_OP_WORD), except a rename asked at_boot, which is only queued."""
    return QUEUED if op == "rename" and args.get("at_boot") is True else SEAT_OP_WORD[op]


def act(seats, once, record, receipt_id, name, op, **args):
    """P37-21 (G89): the Steward starts, stops or recovers ONE named managed seat of this room (any role: ENG, REV, QCA, DESK, VAL, OC)
    through the room's own seat lifecycle, `seats.lifecycle("steward", op, ...)`, so its guards stay (orch#335: or renames a vacant,
    never-started seat through `seats.apply("steward", "rename", {name, to})`, answering outcome renamed and `to`; with `at_boot` it QUEUES the sole OC's move oc -> orch for the
    room's next boot and answers queued, G113): start is vacant-only and fresh unless
    `resume` is true (and `terminal` applies to that one spawn), stop names the observed `generation` (exact, handoff-protected, idle
    unless `force`), recover names `generation` and `action` fresh|resume and needs the room's dead proof. One receipt is one action.
    The Steward room's own sole OC is never stopped or recovered here (it is the seat making the call). -> {outcome, seat, op[,
    generation], receipt[, receipt_error]}: started | stopping (ACCEPTANCE only: the proof is the log's occupant_stop_result) |
    recovered. Raises SeatError: 400 for a bad receipt id, op or argument, 409 for a pending or changed receipt, a recorded refusal or
    any refusal of the lifecycle, recorded on the receipt."""
    _check_receipt(receipt_id)
    if op not in SEAT_OPS:
        raise SeatError(400, f"op is one of {list(SEAT_OPS)}, got {op!r}")
    if not isinstance(name, str) or not name:
        raise SeatError(400, "seat is a seat's name")
    if (extra := sorted(set(args) - set(SEAT_OPS[op]))):
        raise SeatError(400, f"{op} does not take {extra}; it takes {list(SEAT_OPS[op])}")
    if "generation" in args and type(args["generation"]) is not int:
        raise SeatError(400, f"generation must be a whole number, got {args['generation']!r}")
    if op in ("stop", "recover") and "generation" not in args:
        raise SeatError(400, f"{op} needs generation, the one observed for this occupant")
    if op == "rename" and (type(args.get("to")) is not str or not args["to"]):
        raise SeatError(400, "rename needs to, the seat's new name")
    if op == "recover" and args.get("action") not in ("fresh", "resume"):
        raise SeatError(400, "recover needs action, fresh or resume")
    if any(type(args[k]) is not bool for k in ("resume", "terminal", "force", "at_boot") if k in args):
        raise SeatError(400, "resume, terminal, force and at_boot are true or false")
    if (repeat := _admit(once, receipt_id, SEAT_OP_ACTION, config.PROJECT, {"seat": name, "op": op, **args}, SEAT_OP_OUTCOMES)) is not None:
        return repeat
    cfg = roomconfig.current()
    if op in ("stop", "recover") and steward.is_steward_room() and roomconfig.role_table.is_owner(cfg.roles_of(name)) and scoped_holders(cfg, "OC") == (name,):
        _refuse(record, receipt_id, f"{name} is this room's own sole OC, the seat making this call: it is not stopped or recovered here")
    try:
        done = seats.apply(BY, "rename", {"name": name, **args}) if op == "rename" else seats.lifecycle(BY, op, {"name": name, **args})
    except SeatError as e:
        _record(record, receipt_id, "refused", steward_link.detail(outcome=REFUSED, reason=e.detail))
        raise
    out = {"outcome": outcome_word(op, args), "seat": name, "op": op}
    if op == "rename":
        out["to"] = args["to"]
        if "at_boot" in args:
            out["at_boot"] = args["at_boot"]
    elif op != "start":
        out["generation"] = args["generation"]
    elif "generation" in done:
        out["generation"] = done["generation"]
    error = _record(record, receipt_id, "ok", steward_link.detail(**out))
    return {**out, "receipt": receipt_id, **({"receipt_error": error} if error else {})}


def _refuse(record, receipt_id, reason):
    """Record a refusal and raise it as a 409."""
    _record(record, receipt_id, "refused", steward_link.detail(outcome=REFUSED, reason=reason))
    raise SeatError(409, reason)


def _changes(pick, name):
    """True when the pick would change seat `name`: another vendor, or other models on the same one."""
    chair = roomconfig.current().chairs[name]
    return bool(pick) and (pick["vendor"] != chair.vendor or ("models" in pick and pick["models"] != (chair.models or {})))


def _standing_target(reqs, record, receipt_id, name):
    """A vendor pick on a vacant or dead seat supersedes any target waiting for its next handoff, which would otherwise be frozen into
    that handoff and boot the OLD pick (fable 881064 F1). The Steward's own is cleared; the owner's (or any other) stands and refuses the
    ask until he clears it in the cockpit. Nothing is changed before the refusal."""
    row = reqs.target_for(name) if reqs is not None else None
    if row is None:
        return
    if row.get("by") != BY:
        _refuse(record, receipt_id, f"{name} has a pending target that is not the Steward's; it stands until cleared in the cockpit")
    reqs.clear_target(name, "superseded by a Steward vendor pick on the vacant seat", rev=row["rev"])


def _reconfigure(seats, name, pick):
    """P37-19: switch the VACANT seat `name` to the named vendor, or its models on the same vendor, through the registry's own vendor
    and models ops as the Steward (seatreg._authorize narrows it to those two ops on a Steward role; _decorrelated refuses a REV/OC
    same-vendor pair). -> (changed, reason or None). A refusal changes nothing."""
    chair = roomconfig.current().chairs[name]
    try:
        if pick.get("vendor") not in (None, chair.vendor):
            seats.apply(BY, "vendor", {"name": name, "vendor": pick["vendor"], "models": pick.get("models", {})})
        elif "models" in pick and pick["models"] != (chair.models or {}):
            seats.apply(BY, "models", {"name": name, "models": pick["models"]})
        else:
            return False, None
    except SeatError as e:
        return False, e.detail
    return True, None


def _targeted(seats, reqs, record, receipt_id, name, pick):
    """P37-19: a live OC and a vendor/models pick: the cockpit's own route (server._target), so the OC is ordered to hand off and its
    successor boots on the pick; nothing is stopped here. The same fences: a live occupant, no open handoff, and no pending target
    already standing (a Steward ask never overwrites the owner's). The target carries by=steward, so the promotion checks the REV/OC pair.
    ACCEPTANCE only: the proof is the log's later occupant_activated."""
    if reqs is None:
        _refuse(record, receipt_id, "the request service is not up; nothing was ordered")
    occ = seats.occupancy
    if occ.ref(name) is None or occ.ref(name, "candidate") is not None or occ.ref(name, "prev") is not None \
            or any(r.get("target") for r in reqs.open_for(name)):
        _refuse(record, receipt_id, f"{name} has no live occupant, or a handoff is already open on it; nothing was ordered")
    if occ.stopping(name):                      # a stopping occupant keeps its ref until the stop finishes, and cannot hand off (fable 881064 F2)
        _refuse(record, receipt_id, f"{name} is stopping and cannot hand off; nothing was ordered")
    if reqs.target_for(name) is not None:
        _refuse(record, receipt_id, f"{name} already has a pending target; nothing was ordered")
    try:
        launch = roomconfig.chair_row(seats.target_chair(name, {"vendor": pick["vendor"], "models": pick.get("models", {})}, by=BY))
    except SeatError as e:
        _refuse(record, receipt_id, f"{name}: {e.detail}")
    model = launch["models"].get(launch["vendor"]) or "the default model"
    row = reqs.set_target(name, launch["vendor"], launch["models"], launch, by=BY,
                          note=f"The Steward, on the owner's direction, picked {launch['vendor']} ({model}) for the next {name}; "
                               "it stays pending until a handoff promotes it.")
    out = {"outcome": TARGETED, "seat": name, "vendor": launch["vendor"], "model": model, "rev": row["rev"]}
    error = _record(record, receipt_id, "ok", steward_link.detail(**out))
    return {**out, "receipt": receipt_id, **({"receipt_error": error} if error else {})}


def _recovered(seats, record, receipt_id, role, held, fresh=False, pick=None):
    """Every holder of `role` is occupied. The room's own proof decides (Occupancy.recovery -> dead_proof): a role with ONE holder
    whose process it proves dead is released through recover_dead, which rechecks the generation and the proof under the chair's
    lock, then started with its session when it has one. A live, unreadable or changing holder stays as it is, and so does a role
    with several holders (a started seat beside a live sibling would be a second occupant): the ask is refused with the reason.
    A release that succeeds and a start that fails leaves the seat vacant and says so."""
    name = held[0]
    if len(held) != 1:
        why = f"{role} has {len(held)} holders ({', '.join(held)}); recovery needs exactly one"
    elif (found := seats.occupancy.recovery(name))["blocked"] is not None:
        why = f"{name}: {found['blocked']}"
    else:
        how = "resume" if found["resume"] and not fresh else "fresh"
        try:
            seats.occupancy.recover_dead(name, found["generation"], resume=how == "resume")
        except (Refused, Stale, BadGeneration) as e:
            why = f"{name}: {e}"
        else:
            _, bad = _reconfigure(seats, name, pick or {})       # P37-19: a pick switches the released, vacant seat before it starts
            reason = bad if bad is not None else _start(seats, name, role, resume=how == "resume")[0]
            out = ({"outcome": RECOVERED, "seat": name, "how": how} if reason is None
                   else {"outcome": RELEASED, "seat": name, "how": how, "reason": reason})
            if (pick or {}).get("vendor") and bad is None:      # the vendor is repeated only once the switch holds; a refused one names its reason, not the pick
                out["vendor"] = pick["vendor"]
            error = _record(record, receipt_id, "ok", steward_link.detail(**out))
            return {**out, "receipt": receipt_id, **({"receipt_error": error} if error else {})}
    reason = f"{role} is occupied and not proved dead: {why}"
    _record(record, receipt_id, "refused", steward_link.detail(outcome=REFUSED, reason=reason))
    raise SeatError(409, reason)


def _start(seats, name, role, resume=None, fresh=False):
    """-> (reason or None, how). A sole vacant OC resumes reusable saved history. The spawn guard validates that history
    and the sole holder under the chair's lock; a changed decision refuses, never retries fresh. `fresh` starts that OC on a
    new conversation: the sole-holder guard stays, the saved history is neither read nor checked. An explicit dead-recovery
    choice and DESK/VAL retain their existing behavior. No registry lock is held over the spawn."""
    automatic = resume is None and role == "OC"

    def history():
        row = seats.occupancy.seating.last(name) or {}
        return tuple(row.get(k) for k in ("chair", "generation", "session_id", "fresh_required"))

    def guard():
        cfg = roomconfig.current()
        if role not in cfg.roles_of(name) and name not in scoped_holders(cfg, role):    # P37-28c: STEW is the owner, so it holds "OC"
            raise SeatError(409, f"{name} no longer holds {role}")
        if automatic:
            if scoped_holders(cfg, role) != (name,):
                raise SeatError(409, "OC resume needs exactly one holder")
            if not fresh and history() != saved:
                raise SeatError(409, f"{name} saved session changed before start; nothing was started")
        busy = [h for h in scoped_holders(cfg, role) if seats.occupancy.vacancy(h)]
        if busy:
            raise SeatError(409, f"{role} is occupied by {', '.join(busy)}")
    if seats.origin is None:
        return "the room has no server origin yet", None
    try:
        saved = history() if automatic and not fresh else None
        resume = False if fresh else bool(saved[2] and not saved[3]) if automatic else bool(resume)
        seats.occupancy.spawn(name, seats.origin, resume=resume, by=BY, vacant_only=True, guard=guard)
    except Exception as e:                  # noqa: BLE001 — an added seat is kept and reported, never left as a bare 500
        return str(e) or type(e).__name__, None
    return None, "resume" if resume else "fresh"


def _record(record, receipt_id, outcome, detail):
    """Record the outcome. -> None, or what failed: the action stands either way, and the caller says what changed."""
    try:
        record(receipt_id, outcome, detail)
    except Exception as e:                  # noqa: BLE001 — the seat change is made; only its receipt row failed
        return f"the action is done, but its receipt outcome was not recorded: {type(e).__name__}: {e}"
    return None
