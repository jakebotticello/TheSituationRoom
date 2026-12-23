"""P23-3 S1 (plans p23_3_plan_v2/_v3) and orch#66: the switchboard's Steward routes, a room's link to the steward room and the Steward's settings.

There is no link route: the fleet pass (steward_link.Links.ensure) issues every registered room's Steward link, so a room has no enroll or
revoke step (orch#139). The switchboard is that link's one writer.

    GET  /api/steward/settings   auth="machine" (orch#66): the Steward page's settings card
        -> {checkin_min, grace_min, source: file|default}; a bad settings file is a 503 naming it, never the defaults
    POST /api/steward/settings   auth="machine": exactly {checkin_min, grace_min}, whole minutes in steward_settings.BOUNDS
        -> the record as it reads back from disk; a bad body is a 400 naming the key

The switchboard is that file's one writer (room.steward_settings.save); every room reads it.

    GET  /api/steward/restart    auth="machine" (G54): the restart receipt, which outlives the host, and this host's live boot_id
    POST /api/steward/restart    auth="machine": exactly {}; starts the helper task and answers 202 {op_id, old_boot_id} only once the
                                 Scheduler shows it Running. 409 while a helper still runs, 500 naming why it did not start. Success is
                                 never this answer: the page reads the receipt and the new host's boot_id.

    GET  /api/steward/seat           auth="machine" (P38-23): the Steward's own OC seat -> {seat, state: vacant|dead|up|unknown, generation}
    POST /api/steward/seat/recover   auth="machine": exactly {}; steward_seat.recover unchanged (a vacant seat is started, a dead one released
                                 on the room's own proof and started, a live one refused by name). The receipt id is minted here and the
                                 caller is a fixed name no room id can be. The answer is acceptance only: the page claims a recovery only
                                 once the GET reads the seat up.
"""
import functools
import json
import secrets

from . import approval_overrule, registry, room_tasks, roomconfig, service, steward_link, steward_seat, steward_settings, switchboard, switchboard_ctl, switchboard_restart
from .seatreg import SeatError, scoped_holders
from .switchboard_rooms import (CREATE_FIELDS, Refusal, _answer, _body, _entry, accounts_core, configure_core, create_core, create_discard_core,
                                create_resume_core, create_status_core, creates_core, gh_account_core, hide_core, live_receipt, machine_route, move_home_core,
                                refuse_steward_port, refusal_body, run_lifecycle, unregister_retiring)

SETTINGS = "/api/steward/settings"
RESTART = "/api/steward/restart"
SEAT = "/api/steward/seat"
SEAT_RECOVER = "/api/steward/seat/recover"
SEAT_CALLER = "@cockpit"          # the owner's page: not a registry.ID, so it can never be a linked room's name
ROOM_ROUTE = steward_link.ROOM_PATH
LIFECYCLE_OPS = ("start", "restart", "stop")
REGISTRY_OPS = ("hide", "configure", "unregister")
MOVE_OPS = ("move_home", "move_home_undo")        # P36-17: stop, prove, rename the home, flip the row, re-point the tasks, start
READ_OPS = ("create_status", "gh_account", "accounts", "creates")         # P46-13: reads that name no room and carry no receipt: a create's record by id, the gh login the form shows, the push accounts' label and owner, and (P46-22) the recent creates with their full ids
OPS = (*LIFECYCLE_OPS, *REGISTRY_OPS, *MOVE_OPS, "create", "discard", "resume", "mode", "status", *READ_OPS)      # discard (P46-13) and resume (P46-17) name a create, not a room; mode (P23-267) sets the named room's own mode
MUTATION = {"op", "room", "receipt_id", "reason"}
CREATE_REQUIRED = {"op", "receipt_id", "reason", "display_name", "project_dir"}      # a create names no room, so it carries no `room`
ON_CREATE = {"op", "create_id", "receipt_id", "reason"}      # a discard names the create it unwinds and a resume the create it re-enters, so neither carries `room`; resume has no `adopt`, the owner's own pass
FIELDS = {"status": {"op", "room", "op_id", "before"}, "hide": MUTATION | {"hidden"},
          "configure": MUTATION | {"display_name", "canon_foundation"}, "move_home_undo": MUTATION | {"home"}, "mode": MUTATION | {"mode"},
          "create": CREATE_REQUIRED | CREATE_FIELDS, "discard": ON_CREATE, "resume": ON_CREATE, "create_status": {"op", "create_id"}, "gh_account": {"op"},
          "accounts": {"op"}, "creates": {"op"}}      # per-op exact keys; start, restart and stop take MUTATION
REQUIRED = {"status": {"op", "room"}, "create": CREATE_REQUIRED, "discard": ON_CREATE, "resume": ON_CREATE, "create_status": {"op", "create_id"},
            "gh_account": {"op"}, "accounts": {"op"}, "creates": {"op"}}
REASON_MAX = 200


def _builtin_authority(request, caller):
    """Only the composed host's builtin Steward may start, stop or restart a room. A matching id is not authority: a registered legacy
    `steward` row refuses, the bearer must be the builtin's own credential, and this process must be running the Steward."""
    if caller.room_id != service.ID:
        raise Refusal(403, "only the Steward room manages another room's lifecycle")
    host = getattr(request.server, "host", None)
    if host is None or host.own_boot() is None:
        raise Refusal(403, "no composed Steward host is up in this process")
    try:
        if service.ID in registry.load():
            raise Refusal(403, "a registered room named steward exists; the builtin Steward's authority is not conferred by an id")
    except registry.RegistryError:
        raise Refusal(503, "the room registry will not read") from None
    auth = request.headers.get("Authorization") or ""
    if not request.server.credentials.holds_builtin(auth[7:] if auth.startswith("Bearer ") else ""):
        raise Refusal(403, "the credential is not the builtin Steward's own")


def completion(receipt, live, room, op_id, before):
    """Whether THIS restart (op_id) finished, from the helper's receipt and the live identity: ok | pending | failed | superseded | unknown.
    ok needs the receipt to be this op's with state ok, the live boot to be the receipt's boot, and that boot to be new (neither the
    receipt's old boot nor the boot the caller saw before). A later receipt or a third boot is superseded, never this op's success."""
    if not isinstance(receipt, dict) or receipt.get("room_id") != room:
        return "unknown"
    if receipt.get("op_id") != op_id:
        return "superseded"
    state = receipt.get("state")
    if state in room_tasks.IN_FLIGHT:
        return "pending"
    if state != "ok":
        return "failed" if state == "failed" else "unknown"
    boot = receipt.get("boot_id")
    if not boot or boot in (receipt.get("old_boot_id"), before):
        return "unknown"
    if not isinstance(live, dict) or live.get("room_id") != room or not live.get("boot_id"):
        return "unknown"
    return "ok" if live["boot_id"] == boot else "superseded"


def _room_body(request):
    """-> the body of a lifecycle op {op, room, receipt_id, reason} or a status read {op: status, room[, op_id, before]}; exact keys."""
    try:
        body = json.loads(request.body or b"")
    except ValueError:
        raise Refusal(400, f"{ROOM_ROUTE} takes a JSON object") from None
    if not isinstance(body, dict) or body.get("op") not in OPS:
        raise Refusal(400, f"{ROOM_ROUTE} takes op: one of {list(OPS)}")
    fields = FIELDS.get(body["op"], MUTATION)
    required = REQUIRED.get(body["op"], fields)
    if not required <= set(body) or set(body) - fields:
        raise Refusal(400, f"{ROOM_ROUTE} op {body['op']} takes {sorted(fields)} ({sorted(required)} required)"
                           + (f"; it does not handle {sorted(set(body) - fields)}" if set(body) - fields else ""))
    for key in ("receipt_id", "op_id", "create_id"):
        if key in body and not (isinstance(body[key], str) and steward_link.RECEIPT_ID.fullmatch(body[key])):
            raise Refusal(400, f"{key} is 32 lowercase hex")
    if "before" in body and body["before"] is not None and not isinstance(body["before"], str):
        raise Refusal(400, "before is the boot id the caller saw, or null")
    if "reason" in body:
        reason = body["reason"]
        if not (isinstance(reason, str) and 1 <= len(reason.strip()) <= REASON_MAX):
            raise Refusal(400, f"reason is 1 to {REASON_MAX} characters")
        body["reason"] = approval_overrule.redacted(reason.strip())
    return body


def _no_room_answer(request, body):
    """The ops that name no room (P46-13, orch#363, P46-17): the two scalar reads, create_status, create, and the two receipt ops on an existing
    create (discard, resume; the same core and refusals as the cockpit's). -> the answer object, or None for an op that names a room."""
    op = body["op"]
    if op in ("gh_account", "accounts"):                 # scalar reads: the login the Create form shows (the Steward posts it back as gh_confirm) and the push accounts' label and owner; no room, no receipt
        return {"op": op, "result": (gh_account_core if op == "gh_account" else accounts_core)()}
    if op == "creates":                                  # the recent creates with their full ids (P46-22); a pure read of the records folder
        return {"op": op, "result": creates_core()}
    if op == "create_status":                            # a create's record as the page reads it; a pure read that advances nothing
        return {"op": op, "create_id": body["create_id"], "result": create_status_core(body["create_id"])}
    sent = {"receipt_id": body.get("receipt_id"), "reason": body.get("reason"), "boot_id_before": None, "op_id": None}      # a reply names no boot or op
    if op == "create":                                   # no room is named: the registry generates the id, and the answer names it
        answer = create_core({key: body[key] for key in CREATE_FIELDS if key in body}, request.server.credentials, request.server.fleet_rows)
        return {"op": op, "room": answer["room"]["id"], **sent, "result": answer}
    if op in ("discard", "resume"):                      # a discard answers its receipt view, a final one included; a resume answers the flow's view after the run, never with adopt
        core = create_discard_core if op == "discard" else create_resume_core
        return {"op": op, "create_id": body["create_id"], **sent, "result": core(request.server, body["create_id"])}
    return None


def mode_core(room, mode, receipt):
    """P23-267: set one linked room's own mode over its steward link; the room writes it (Mode.set), this process never touches that room's
    home. -> {mode: the room's stored read-back}. A refusal before anything left, or the room's own 4xx answer (auth, input, an old route), is a
    409 (nothing changed); a request that had begun to leave without a usable answer, a room 5xx, or an answer that does not echo this receipt,
    room, mode and source "state", is a 502: the room may have changed, so the caller reconciles with room_state's mode and never reruns the receipt."""
    from . import mode as room_mode
    try:
        room_mode.check(mode)
        status, answer, _ = steward_link.set_mode(room, mode, receipt)
    except ValueError as exc:
        raise Refusal(400, str(exc)) from None
    except steward_link.StewardLinkError as exc:
        raise Refusal(502 if exc.maybe_sent else 409,
                      f"room {room} mode {mode}: {exc.kind}: {exc}" + ("; it may have changed, read room_state's mode" if exc.maybe_sent else "; nothing was changed")) from None
    if status != 200:
        detail = next((answer[k] for k in ("detail", "error") if isinstance(answer, dict) and isinstance(answer.get(k), str)), "no detail")
        if status >= 500:      # Mode.set writes mode.json before it records the event, so a room's 5xx may already have changed the mode
            raise Refusal(502, f"room {room} answered {status} to the mode change: {detail[:300]}; it may have changed, read room_state's mode")
        raise Refusal(409, f"room {room} answered {status} to the mode change: {detail[:300]}; nothing was changed"
                           + ("; a 404 means the room still runs an older daemon" if status == 404 else ""))
    answer = answer if isinstance(answer, dict) else {}
    echo = answer.get("mode")
    if not (isinstance(answer.get("receipt"), dict) and answer["receipt"].get("id") == receipt and isinstance(echo, dict)
            and echo.get("mode") == mode and echo.get("source") == "state"):
        raise Refusal(502, f"room {room} answered 200 to the mode change without the expected echo (receipt, mode {mode}, source state); "
                           "it may have changed, read room_state's mode")
    return {"mode": echo}


def room_route(request, caller):
    if not isinstance(caller, switchboard.Room):
        return _answer(401, {"error": "a room credential is required"})
    try:
        _builtin_authority(request, caller)
        body = _room_body(request)
        op = body["op"]
        answer = _no_room_answer(request, body)
        if answer is not None:
            return _answer(200, answer)
        room = body["room"]
        if room == service.ID:
            raise Refusal(409, "the Steward cannot be started, stopped, restarted, hidden, configured or unregistered from here")
        if op == "status":
            read = live_receipt(_entry(room))
            done = completion(read["receipt"], read["live"], room, body.get("op_id"), body.get("before")) if body.get("op_id") else None
            return _answer(200, {"op": op, "room": room, "op_id": body.get("op_id"), "completion": done, **read})
        refuse_steward_port(_entry(room), op)            # before any core call, whatever id holds 8781
        if op == "mode":                                 # the room writes its own mode; no launch, so no boot id before and no op id
            status, before, answer = 200, None, {"room": _entry(room), **mode_core(room, body["mode"], body["receipt_id"])}
        elif op in REGISTRY_OPS:                          # registry rows only: no launch, so no boot id before and no op id
            status, before = 200, None
            if op == "unregister":                       # the row may be gone while the credential or link is not: the answer says which
                answer = unregister_retiring(request.server, room)
            else:
                answer = ({"room": hide_core(room, body["hidden"])} if op == "hide" else
                          {"room": configure_core(room, body["display_name"], body["canon_foundation"]), "canon_effect": "next ignition"})
        elif op in MOVE_OPS:                             # a move's target is the registry's, not a caller's; an undo names the retired home it returns to
            status, answer = 200, move_home_core(request.server, room, body["home"] if op == "move_home_undo" else None)
            before = answer["boot_id_before"]
        else:
            status, answer, before = run_lifecycle(request.server, op, room)
    except Refusal as refusal:
        return _answer(refusal.status, refusal_body(refusal))
    return _answer(status, {"op": op, "room": room, "receipt_id": body["receipt_id"], "reason": body["reason"],
                            "boot_id_before": before, "op_id": answer.get("op_id"), "result": answer})


@machine_route
def settings_get(request):
    try:
        return _answer(200, steward_settings.load().as_dict())
    except steward_settings.SettingsError as exc:
        raise Refusal(503, str(exc)) from None


@machine_route
def settings_post(request):
    body = _body(request, SETTINGS, set(steward_settings.DEFAULTS))
    try:
        return _answer(200, steward_settings.save(body).as_dict())
    except steward_settings.SettingsError as exc:
        raise Refusal(400, str(exc)) from None
    except OSError as exc:
        raise Refusal(503, f"the settings file could not be written ({type(exc).__name__})") from None


@machine_route
def restart_get(request):
    return _answer(200, {"receipt": switchboard_restart.read_receipt(), "boot_id": request.server.boot_id})


@machine_route
def restart_post(request):
    _body(request, RESTART, set())
    try:
        launched = switchboard_restart.launch(request.server.boot_id)
    except switchboard_restart.Busy as exc:
        raise Refusal(409, str(exc)) from None
    except (switchboard_restart.RestartError, switchboard_ctl.SwitchboardError, OSError) as exc:
        raise Refusal(500, f"the Steward restart was not started: {exc}") from None
    return _answer(202, {**launched, "old_boot_id": request.server.boot_id})


def _steward_room(request):
    """-> (room, store) of the Steward room this process runs, or a named 503. Nothing else is ever asked."""
    host = getattr(request.server, "host", None)
    live = host.steward_room() if host is not None else None
    if live is None:
        raise Refusal(503, "the Steward room is not up in this process")
    room, _ = live
    if room is None or room.seats is None or room.seats.occupancy is None:
        raise Refusal(503, "the Steward room's seats are not enabled")
    return live


@machine_route
def seat_get(request):
    room, _ = _steward_room(request)
    held = scoped_holders(roomconfig.current(), "OC")
    if len(held) != 1:
        raise Refusal(409, f"the Steward has {len(held)} OC holders ({', '.join(held) or 'none'}); the seat card needs exactly one")
    occupancy = room.seats.occupancy
    state, current = occupancy.seat_state(held[0]), occupancy.ref(held[0])
    return _answer(200, {"seat": held[0], "state": state or "unknown", "generation": current.generation if current is not None else None})


@machine_route
def seat_recover_post(request):
    _body(request, SEAT_RECOVER, set())
    room, store = _steward_room(request)
    receipt = secrets.token_hex(16)
    try:
        out = steward_seat.recover(room.seats, functools.partial(steward_link.once, room.log, store),
                                   functools.partial(steward_link.record_outcome, room.log, store), receipt, SEAT_CALLER)
    except SeatError as exc:
        raise Refusal(exc.status, exc.detail) from None
    return _answer(200, {**out, "receipt": {"id": receipt}})


def add_routes(register, flags=None):
    register("POST", ROOM_ROUTE, room_route, auth="room")
    register("GET", RESTART, restart_get, auth="machine")
    register("POST", RESTART, restart_post, auth="machine")
    register("GET", SETTINGS, settings_get, auth="machine")
    register("POST", SETTINGS, settings_post, auth="machine")
    register("GET", SEAT, seat_get, auth="machine")
    register("POST", SEAT_RECOVER, seat_recover_post, auth="machine")
