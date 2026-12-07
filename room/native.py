"""The native mail transport's room side (Piece B S2, P18-13): the one function behind /api/chair/native/<op>.

The room-receipts mod calls `handle` over HTTP; the S3 file-control transport calls it in process. Both get the same
answers and the same refusals. The mod pulls a chair's mail, so this is where a chair cuts over to it (`hello`), where
the mod learns a pending fence and the open claim after a reload (`status`), and where each attempt is recorded before,
during and after its submit (`claim`, `receipt`, `bound`, `settled`). The attempt rules live in room/batches.py; this
module checks WHO is asking (the chair's current occupant, the session that said hello, the epoch it holds) and echoes
what the room recorded. Nothing here releases an attempt, acks a batch or marks mail read.

Every op takes exactly its keys: an unknown or missing one is refused by name (canon 0.4: a write that returns 200 and
does nothing is this project's signature defect), and a call batches.py refuses is a 409 naming it, never a quiet no-op.
"""
import contextlib
import time

from . import batches, bridge, db, native_ctl, roomconfig
from .writes import RoomError

TRANSPORT = "native"
VERSION = 1
IDLE_S = 10                 # the room's own occupancy view must agree the chair is idle this long before the mod pulls
SETTLE_WINDOW_S = 120       # a delivery_unknown younger than this (a batch that just settled) does not block a cutover

KEYS = {
    "status": {"session_id", "v"},
    "hello": {"session_id", "capable", "v"},
    "claim": {"session_id", "epoch"},
    "receipt": {"session_id", "epoch", "claim_id", "stage"},
    "bound": {"session_id", "epoch", "claim_id", "turn_id"},
    "settled": {"session_id", "epoch", "claim_id", "turn_id", "reason", "is_aborted"},
}
OPTIONAL = {"settled": {"reason", "is_aborted"}}      # a completion that names neither is ambiguous (batches.settled)
STAGES = ("accepted", "ambiguous")


def _text(op, body, key):
    v = body[key]
    if not isinstance(v, str) or not v:
        raise RoomError(400, f"native/{op}: {key} must be a non-empty string, got {v!r}")
    return v


def _check(op, body):
    """The body, after the op is known and its keys are exactly the op's."""
    if op not in KEYS:
        raise RoomError(404, f"native has no op {op!r}; it has {sorted(KEYS)}")
    if not isinstance(body, dict):
        raise RoomError(400, f"native/{op} body must be a JSON object")
    unknown = sorted(set(body) - KEYS[op])
    if unknown:
        raise RoomError(400, f"/api/chair/native/{op} does not handle {unknown}; it accepts {sorted(KEYS[op])}")
    missing = sorted(k for k in KEYS[op] - OPTIONAL.get(op, set()) if k not in body)
    if missing:
        raise RoomError(400, f"native/{op} needs {missing}")
    _text(op, body, "session_id")
    if "v" in body and body["v"] != VERSION:
        raise RoomError(400, f"native/{op}: v must be {VERSION}, got {body['v']!r}")
    if "epoch" in body and (type(body["epoch"]) is not int or body["epoch"] < 1):
        raise RoomError(400, f"native/{op}: epoch must be a positive integer, got {body['epoch']!r}")
    if op == "hello" and type(body["capable"]) is not bool:
        raise RoomError(400, f"native/hello: capable must be true or false, got {body['capable']!r}")
    if op == "receipt" and body["stage"] not in STAGES:
        raise RoomError(400, f"native/receipt: stage must be one of {list(STAGES)}, got {body['stage']!r}")
    for key in ("claim_id", "turn_id"):
        if key in body:
            _text(op, body, key)
    if body.get("reason") is not None and not isinstance(body["reason"], str):
        raise RoomError(400, f"native/settled: reason must be a string, got {body['reason']!r}")
    if body.get("is_aborted") is not None and type(body["is_aborted"]) is not bool:
        raise RoomError(400, f"native/settled: is_aborted must be true or false, got {body['is_aborted']!r}")
    return body


def _view(store, chair):
    """{transport, epoch, state}: who delivers to the chair now. A chair with no record is the legacy hook at epoch 0."""
    transport, epoch, enabled = batches._active(store, chair)
    return {"transport": transport, "epoch": epoch, "state": "enabled" if enabled else "fenced"}


def _idle(room, chair):
    """Whether the room's own occupancy view has called the chair idle, and quiet, for IDLE_S: the half of the pull
    condition the mod cannot see (it also waits for its own turn.complete)."""
    occ = room.occupancy
    return bool(occ is not None and occ.state(chair) == "idle" and occ.quiet_s(chair) >= IDLE_S)


def _status(room, chair, generation, b):
    seen = getattr(room, "native_seen", None)
    if seen is None:
        seen = room.native_seen = {}
    seen[chair] = time.time()                      # the order watch's mod-silence clock (native_watch)
    open_ = batches.unresolved(room.store, chair)
    return {**_view(room.store, chair), "idle": _idle(room, chair), "open_claim": open_[0] if open_ else None}


def active_mail(room, chair, generation):
    """The mail mode `generation` of `chair` was LAUNCHED with, from that launch's own echo: "native" or "hook". Anything the
    room cannot show for that generation (no occupant, another generation, a row from before native) is hook."""
    occ = room.occupancy
    ref = occ.ref(chair) if occ is not None else None
    if ref is None or ref.generation != generation:
        return "hook"
    return (ref.echo or {}).get("mail", "hook")


def _delivery_unknown_old(store, chair):
    """The delivery_unknown ids older than the settle window (an unreadable stamp counts as old: it fails closed)."""
    now = time.time()
    out = []
    for i, sent_at in bridge.unconfirmed(store, chair).items():
        ts = bridge.epoch_of({"ts": sent_at})
        if ts is None or now - ts > SETTLE_WINDOW_S:
            out.append(i)
    return out


def _fence_predates_hello(store, chair, generation):
    """Whether the chair's newest transport epoch was logged before this generation's FIRST native_hello. Log order, not a
    first-hello test: _hello records before its gates, so the hello that asks is itself the first one on a respawn."""
    key = batches._key(chair)      # the epoch is filed under the canonical chair (batches._Newest), so this reads the same one
    fence = next((e for e in reversed(store.bucket(("event", "transport_epoch"))) if batches._key(e["meta"].get("chair")) == key), None)
    first = next((e for e in store.bucket(("event", "native_hello"))
                  if batches._key(e["meta"].get("chair")) == key and e["meta"].get("generation") == generation), None)
    return fence is not None and first is not None and fence["seq"] < first["seq"]


def _hello(room, chair, generation, b):
    """The mod says what it can do. A generation LAUNCHED with mail native, capable, with nothing standing, cuts the chair
    over (fence, then enable: nobody delivers in between). The gate is the launch's own mode (active_mail), never the
    seat's desired one: setting native on a running hook generation must not let its mod cut over early. Anything else
    is recorded and the chair stays on the hook; a chair already on native is told its state and nothing changes, except
    that a fence logged before this generation's first hello (a respawn) is lifted through the same cutover, and a fence
    this generation caused (a retry of its own hello) never is."""
    store, log, arc = room.store, room.log, room._arc(chair)
    if active_mail(room, chair, generation) != "native":
        raise RoomError(403, f"native/hello refused: {chair} generation {generation} was launched with mail hook; the mode "
                             f"changes at its next launch")
    batches._record(store, log, "native_hello", chair, arc, generation, b["session_id"], capable=b["capable"])
    view = _view(store, chair)
    lift = view["transport"] == TRANSPORT and view["state"] == "fenced" and _fence_predates_hello(store, chair, generation)
    if (view["transport"] == TRANSPORT and not lift) or not b["capable"]:
        return view
    occ = room.occupancy
    with occ.chair_lock(chair) if occ is not None else contextlib.nullcontext():
        standing = batches.unresolved(store, chair)
        if standing:
            raise RoomError(409, f"native/hello refused: {len(standing)} unresolved attempt(s) stand for {chair}, "
                                 f"claims {[a['claim_id'] for a in standing]}; a bound answer or a recorded human release clears them")
        old = _delivery_unknown_old(store, chair)
        if old:
            raise RoomError(409, f"native/hello refused: delivery_unknown mail older than {SETTLE_WINDOW_S}s stands for "
                                 f"{chair}, ids {old}; a read or a recorded human decision clears it")
        batches.enable(store, log, chair, arc, TRANSPORT, batches.fence(store, log, chair, arc, TRANSPORT))
    return _view(store, chair)


def _claim_event(store, chair, claim_id):
    return next((e for e in store.bucket(("event", "batch_claim"))
                 if e["id"] == claim_id and batches._key(e["meta"].get("chair")) == batches._key(chair)), None)


def _epoch(room, chair, generation, b):
    """The epoch a mail call names, after the two gates: the session is the one that said hello for THIS generation (and
    was capable), and the epoch is right for the call. A new claim must name the epoch the room holds the chair at for
    native. A call about an existing claim (receipt, bound, settled) must name the epoch that claim was made at, which a
    fence has since moved past: the answer to an attempt already submitted is still evidence (r9 §1), and batches decides
    whether it is the open claim."""
    store = room.store
    hello = next((e["meta"] for e in reversed(store.bucket(("event", "native_hello")))
                  if e["meta"].get("chair") == chair and e["meta"].get("generation") == generation), None)
    if hello is None or hello["session"] != b["session_id"] or not hello["capable"]:
        raise RoomError(409, f"native: session {b['session_id']!r} is not the capable session that said hello for {chair} "
                             f"generation {generation}")
    if "claim_id" in b:
        c = _claim_event(store, chair, b["claim_id"])
        if c is None:
            raise RoomError(409, f"native: {b['claim_id']!r} is not a claim of {chair}")
        if (c["meta"].get("transport"), c["meta"].get("epoch")) != (TRANSPORT, b["epoch"]):
            raise RoomError(409, f"native: claim {b['claim_id']} was made at {c['meta'].get('transport')} epoch "
                                 f"{c['meta'].get('epoch')}, not native at {b['epoch']}")
        return b["epoch"]
    view = _view(store, chair)
    if view["transport"] != TRANSPORT or view["epoch"] != b["epoch"]:
        raise RoomError(409, f"native: {chair} is held by {view['transport']} at epoch {view['epoch']}, not native at {b['epoch']}")
    return b["epoch"]


def _claim(room, chair, generation, b):
    epoch = _epoch(room, chair, generation, b)
    got = batches.claim(room.store, room.log, chair, room._arc(chair), room._since(chair), generation, b["session_id"],
                        TRANSPORT, epoch)
    if got is None:
        return {"batch_id": None}                  # nothing waits, an attempt stands, or the chair is fenced
    return {"batch_id": got["batch_id"], "claim_id": got["claim_id"], "text": got["text"]}


def _receipt(room, chair, generation, b):
    epoch = _epoch(room, chair, generation, b)
    c = _claim_event(room.store, chair, b["claim_id"])
    if not batches.receipt(room.store, room.log, chair, room._arc(chair), generation, b["session_id"], c["meta"]["batch_id"],
                           b["stage"], "native_submit", b["claim_id"], transport=TRANSPORT, epoch=epoch,
                           body_sha256=c["meta"]["body_sha256"], claim_id=b["claim_id"]):
        raise RoomError(409, f"native/receipt: {b['stage']} for claim {b['claim_id']} was not recorded (not the open claim, "
                             f"or already recorded)")
    return {"ok": True, "stage": b["stage"]}


def _bound(room, chair, generation, b):
    epoch = _epoch(room, chair, generation, b)
    if not batches.bound(room.store, room.log, chair, room._arc(chair), generation, b["session_id"], b["claim_id"],
                         b["turn_id"], TRANSPORT, epoch):
        raise RoomError(409, f"native/bound: claim {b['claim_id']} did not bind to turn {b['turn_id']} (not the open claim, "
                             f"or already bound)")
    return {"ok": True, "stage": "bound"}


def _settled(room, chair, generation, b):
    epoch = _epoch(room, chair, generation, b)
    stage = batches.settled(room.store, room.log, chair, room._arc(chair), generation, b["session_id"], b["claim_id"],
                            b["turn_id"], b.get("reason"), b.get("is_aborted"), TRANSPORT, epoch)
    if stage is None:
        raise RoomError(409, f"native/settled: claim {b['claim_id']} is not {chair}'s open attempt, or turn {b['turn_id']} "
                             f"is not the turn it bound to, or its ambiguous receipt was not recorded (a fence moved past "
                             f"the claim)")
    return {"ok": True, "stage": stage}


def _unsafe(room, chair, cur):
    """Why the chair's mail cannot move back to the hook yet: one reason each, [] when it can. The proof is that nothing
    from an earlier generation can still submit: no handoff or spawn open, no older credential live (the room revokes them
    once the old process's stop is proven), and no native attempt standing."""
    occ, why = room.occupancy, []
    if occ.ref(chair, "prev") is not None or occ.ref(chair, "candidate") is not None:
        why.append("a handoff is open")
    if occ.launching(chair):
        why.append("a spawn of it is in flight")
    older = sorted(set(occ.chairs.generations(chair)) - {cur.generation})
    if older:
        why.append(f"generation(s) {older} still hold a credential")
    standing = batches.unresolved(room.store, chair)
    if standing:
        why.append(f"{len(standing)} native attempt(s) stand, claims {[a['claim_id'] for a in standing]}")
    return why


def _refuse_note(room, chair, generation, why):
    """One loud note to the OC holders (else the DESK holders) per chair generation: the chair stays fenced."""
    store, log, arc = room.store, room.log, room._arc(chair)
    if any(e["meta"].get("chair") == chair and e["meta"].get("generation") == generation
           for e in store.bucket(("event", "native_restore_refused"))):
        return None
    text = (f"{chair} generation {generation} launched with mail hook, but its mail is still held by native, and the move "
            f"back was REFUSED: {'; '.join(why)}. It stays fenced: nothing delivers to it until the cause clears (a bound "
            f"answer, a recorded release, the old generation gone) and the next pass retries, you decide, or you respawn "
            f"it with mail native (that generation's hello lifts the fence).")
    meta = {"event": "native_restore_refused", "chair": chair, "generation": generation, "why": why}
    return db.record(log, store, frm="room", to=roomconfig.current().incident_to(arc, chair), kind="say", arc=arc, refs=[],
                     body=text, meta=meta)


def reconcile(room):
    """Give a chair's mail back to the hook once a generation launched with mail hook is current and nothing older can still
    submit (REV 209160, OC 209212). One pass over every chair, run from the native tick. -> the events it recorded.
    A chair the log still gives to native, whose current generation was launched with hook: under the chair lock, fence
    first; if anything is unsafe it STAYS fenced and OC is told once; if nothing is, enable the hook at a new epoch and
    record `native_restore`. It never enables on a failed proof and never claims mail works."""
    occ, store, log, out = room.occupancy, room.store, room.log, []
    for chair in list(occ.adapters):
        cur = occ.ref(chair)
        if cur is None or batches._active(store, chair)[0] != TRANSPORT or active_mail(room, chair, cur.generation) == "native":
            continue
        arc = room._arc(chair)
        with occ.chair_lock(chair):
            transport, _, enabled = batches._active(store, chair)
            if transport != TRANSPORT or occ.ref(chair) is not cur:
                continue                               # moved while this pass waited for the lock
            why = _unsafe(room, chair, cur)
            if why:
                if enabled:
                    batches.fence(store, log, chair, arc, TRANSPORT)
                note = _refuse_note(room, chair, cur.generation, why)
                out.extend([note] if note else [])
                continue
            epoch = batches.fence(store, log, chair, arc, batches.LEGACY)
            batches.enable(store, log, chair, arc, batches.LEGACY, epoch)
            out.append(batches._record(store, log, "native_restore", chair, arc, cur.generation, None, epoch=epoch,
                                       transport=batches.LEGACY))
    return out


def tick(room, handles, mods_of):
    """One native tick: serve every mods chair's control files, then run the hook-return reconcile. Each part is its own
    try, so a bad control dir never costs the reconcile or the other way round. -> {"native_ctl": the problems or None,
    "native_reconcile": the problem or None}, the strings the caller names in the room's errors."""
    out = {"native_ctl": None, "native_reconcile": None}
    try:
        control = native_ctl.Control(lambda op, chair, generation, body: handle(room, op, chair, generation, body))
        out["native_ctl"] = "; ".join(native_ctl.run_pass(control, handles, mods_of)["errors"]) or None
    except Exception as e:  # noqa: BLE001 — named, and the reconcile below still runs
        out["native_ctl"] = f"{type(e).__name__}: {e}"
    try:
        reconcile(room)
    except Exception as e:  # noqa: BLE001 — named
        out["native_reconcile"] = f"{type(e).__name__}: {e}"
    return out


def mail_view(room):
    """-> {chair: {desired, active, transport, epoch, state}} for chairs where any of the three is not the plain hook: what
    the seat's mode WILL be at its next launch beside what its running generation was launched with and who delivers
    now, so a change on an occupied seat is never mistaken for a live switch."""
    occ, cfg, out = room.occupancy, roomconfig.current(), {}
    for chair in list(occ.adapters):
        cur = occ.ref(chair)
        active = active_mail(room, chair, cur.generation) if cur is not None else None
        view = _view(room.store, chair)
        desired = cfg.mail_of(chair)
        if "native" in (desired, active) or view["transport"] != batches.LEGACY:
            out[chair] = {"desired": desired, "active": active, **view}
    return out


_OPS = {"status": _status, "hello": _hello, "claim": _claim, "receipt": _receipt, "bound": _bound, "settled": _settled}


def handle(room, op, chair, generation, body):
    """One native call from `chair`'s current occupant (`generation`). -> the op's echo dict; raises RoomError."""
    body = _check(op, body)
    if "." in chair:
        raise RoomError(403, f"native/{op}: only a chair's current occupant mails natively, not {chair}")
    return _OPS[op](room, chair, generation, body)
