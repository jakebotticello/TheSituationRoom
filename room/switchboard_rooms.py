"""T2 / P21-2 (contract §4): room management at the switchboard, the one writer of the registry and of room start and restart.

    POST /api/rooms/create      {display_name, project_dir, canon_foundation?, arc?, scaffold?, start_now?, owner?, repo?, git_name?, git_email?,
                                 gh_confirm?, account?, roster?, guest?, guest_thread?}
                                roster: role names for the seats beside the OC (omitted: DESK, REV, VAL, QCA; []: the OC alone)
                                desk_grants: the DESK's grants, from ["configs", "delete"] (omitted or []: none; the form posts both ticked)
                                a refusal that came from a create's record also carries {create_id}
                                -> {room, task_error, scaffold, create_id, outcome, steps}
                                scaffold:true first builds the project (room/scaffold.py) in an absent or empty project_dir; the work is a
                                recorded flow (room/create_flow.py); start_now:false stops after the registry row (the flow reads paused)
    GET  /api/rooms/create?id=<create_id>            -> the flow's record as the page reads it (a failing step's reason may name a path); a pure read
    POST /api/rooms/create/resume {create_id, adopt?} -> the record after re-entering at the first unfinished step
    POST /api/rooms/create/discard {create_id}       -> the discard receipt (P46-12): unregisters an inactive room this create made; names what stays
    POST /api/rooms/hide        {id, hidden}
    POST /api/rooms/unregister  {id}                 -> {room, credential, steward_link, tasks, note, created}   (created: P46-20, a Create-made room's folder retire)
    POST /api/rooms/configure   {id, display_name, canon_foundation} -> {room, canon_effect}   (the registry half only)
    POST /api/rooms/start | restart  {id}            -> {room} | {restarting, op_id, room} for restart
                                a Start of a room with a valid park marker is a Wake: -> {room, woke, boot_id, reset, note} (P55-9 S2)
    POST /api/rooms/park        {id}                 -> {room, parked, stopped, proof, reset[, seats_ended, note]}: the room's own gate
                                (Dormant, nothing busy or unreadable), then Stop's drain/stop/proof, then a marker and a retry-record reset
    GET  /api/rooms/restart?id=                      -> {receipt, live}
    GET  /api/rooms/bundled                          -> {state, create_id}   (P49-27: the TSaR room's seed trigger; seed_bundled makes the create at start)
    GET  /api/rooms/gh_account                      -> {login, credential}   (P46-5 b: the account the Create form shows; one read-only G2)
    GET  /api/rooms/accounts                         -> {accounts: [{label, owner}]}   (the push broker's enrolled accounts, the form's dropdown)

Every route is auth="machine": a room's or a guest's credential never reaches one. A body takes exactly the keys named; an
unhandled key is refused by name and every mutation echoes what it changed, so a page checks the echo, never the status code.
A start or restart reads the registered port's identity first and refuses by name, before any room_tasks call, when the
port answers as another room or answers unreadably. A hang is UNKNOWN, so it passes to the task helpers, which check the listener and identity themselves. Start stays a Task Scheduler control (room_tasks.start).
Room name and theme (arc identity) stay the room's own and are not touched here.
"""
import functools
import json
import secrets

from . import (bundled_room, create_discard, create_flow, create_steps, credential_watch, gh_remote, git_step, local_http, parked, push_step, registry, resolve, room_stop, room_tasks, roomconfig,
               service, steward, steward_link, switchboard, switchboard_creds, switchboard_drain, trash)

IDLE_TASK_STATES = frozenset({"Ready", "Disabled", "Missing"})      # room_tasks.ps1's task state when nothing can start the room; Queued, Running, Unknown and an absent state are not

class Refusal(Exception):
    """A named refusal. `create_id` rides on one that came from a create's record, so the page can track the create it started."""

    def __init__(self, status, message, create_id=None):
        super().__init__(message)
        self.status, self.message, self.create_id = status, message, create_id


def _answer(status, body):
    return switchboard._json(status, body)


def refusal_body(refusal):
    """A refusal's answer body: its message, and the create_id when it came from a create's record. Shared by the machine and Steward routes."""
    return {"error": refusal.message, **({"create_id": refusal.create_id} if refusal.create_id else {})}


def machine_route(fn):
    """The handler runs only for the machine caller; a Refusal or a mapped failure becomes its named answer."""
    @functools.wraps(fn)
    def wrapped(request, caller):
        if not isinstance(caller, switchboard.Machine):
            return _answer(401, {"error": "a machine credential is required"})
        try:
            return fn(request)
        except Refusal as refusal:
            print(f"rooms refused {request.path} {refusal.status}: {refusal.message}", flush=True)      # a refusal only the page sees is the §0.4 signature
            return _answer(refusal.status, refusal_body(refusal))
    return wrapped


def _body(request, route, fields, required=None):
    """The JSON object body, with exactly `fields` allowed and `required` (default all) present."""
    try:
        body = json.loads(request.body or b"")
    except ValueError:
        raise Refusal(400, f"{route} takes a JSON object") from None
    required = fields if required is None else required
    if not isinstance(body, dict) or not required <= set(body):
        raise Refusal(400, f"{route} takes {sorted(fields)}" + (f" ({sorted(required)} required)" if required != fields else ""))
    if set(body) - fields:
        raise Refusal(400, f"{route} does not handle {sorted(set(body) - fields)}; it takes {sorted(fields)}")
    return body


def _entry(room_id):
    if not isinstance(room_id, str) or not registry.ID.fullmatch(room_id):
        raise Refusal(400, f"invalid room id {room_id!r}")
    try:
        entry = registry.load().get(room_id)
    except registry.RegistryError as exc:
        raise Refusal(503, f"the room registry will not read: {exc}") from None
    if entry is None:
        raise Refusal(404, f"unknown room {room_id}")
    return entry


def _on_its_port(entry):
    """Refuse by name unless the registered port is down or answers AS this room: nothing else reaches room_tasks."""
    row = switchboard.room_row(entry)
    if row["error"] and not row.get("unanswered"):
        raise Refusal(409, f"room {entry['id']} is not provably on its port: {row['error']}")
    return row


CREATE_FIELDS = {"display_name", "project_dir", "canon_foundation", "arc", "scaffold", "start_now",
                 "owner", "repo", "git_name", "git_email", "gh_confirm",   # P46-4/5: the git step and the remote step (the Create form's own click is gh_confirm)
                 "account",                                                # orch 990315: the push account's label, picked from the broker's list
                 "roster", "desk_grants", "guest", "guest_thread",         # P46-3/8: the roster roles, the DESK's two grants and the optional guest (engi4 984749, engi6 985195)
                 "oc_vendor"}                                              # the friends preview: the one OC's vendor, claude or codex (absent: claude), strict in create_steps.Check


def _scaffold_reuse(made):
    """P46-6: a canon group whose old root was gone is named, path-free. -> a list, empty when nothing was reused."""
    if made and made.get("canon_group") == "replaced":
        return [f"canon group {made['group']!r}: its old root is gone"]
    return []


def create_core(body, credentials, probe, flow=None):
    """Register one room, first scaffolding its project when `scaffold` is true; shared by the cockpit's machine route and the Steward's.
    `body` holds only CREATE_FIELDS. -> {room, task_error, scaffold, reused, create_id, outcome, steps}; `reused` names, path-free, a canon
    group whose old root was gone and a retired room home the registry reused. A non-null task_error means the row exists
    and its task was not ensured. P46-1: the work is one recorded flow (room/create_flow.py); steps check, scaffold, registry and task run
    here, in order, as today's calls (room/create_steps.py), and the later steps run from the watch or a Resume. A step that failed before
    a room row exists is today's Refusal, with today's text; one that failed after it (the row exists) is a Refusal that names the create
    and the room. `start_now` other than true stops after the registry row: the flow reads paused.
    orch#152: the `boot` step arms the finite boot watcher (`credentials`, `probe` are the server's) once the task is ensured, because the
    task starts the room without run_lifecycle and nothing else would issue its credentials and Steward link before the next Steward boot,
    and is done only when the link reads whole. A failed task arms nothing: nothing starts. The watcher's window is
    credential_watch.BOOT_WINDOW_S (600 s); a boot past it waits for a person's Resume (a daemon start skips a paused flow). A refused scaffold or registry
    write arms nothing. `flow` (P49-27) is a flow the caller already made, so it can record the create_id before any step runs; a caller that
    passes one has built it from the same `body` (git_step.fill_blanks included)."""
    create_steps.set_boot_arm(boot_arm(credentials, probe))
    flow = flow or create_steps.new_flow(git_step.fill_blanks(dict(body)))       # an existing repo's origin and identity fill the form's blank git fields once, before the record is made
    try:
        record = flow.advance(until="boot")
    except create_flow.StepError as exc:                  # the record exists: the caller always gets its id
        raise Refusal(exc.status, f"{exc.message} (create {flow.create_id})", flow.create_id) from None
    steps = {step["step"]: step for step in record["steps"]}
    for name in ("check", "scaffold", "git", "registry"):
        step = steps[name]
        if step["state"] == "failed":
            row = (steps["registry"]["applied"] or {}).get("room_id") if step["applied"] is not None else None
            text = step["reason"] if step["applied"] is None else f"{step['reason']} (create {record['create_id']}" + (f", room {row})" if row else ")")
            gone = name == "check" and create_steps.STORE.discard_unstarted(record)      # P46-6 F5: a refused check that proves nothing happened leaves no record, so no id
            raise Refusal((step["echo"] or {}).get("status", 500 if step["applied"] is None else 409), text, None if gone else record["create_id"])
    entry = steps["registry"]["applied"]["entry"]
    made = steps["scaffold"]["applied"] if steps["scaffold"]["state"] in ("done", "kept") else None
    reused = [*_scaffold_reuse(made), *(steps["registry"]["applied"].get("reused") or [])]
    task = steps["task"]
    task_error = task["reason"] if task["state"] == "failed" else None
    if create_flow.outcome(record) in ("running", "waiting"):
        _watch(flow.create_id)
    return {"room": entry, "task_error": task_error, "scaffold": made, "reused": reused, **{key: value for key, value in create_flow.view(record).items()
                                                                          if key in ("create_id", "outcome", "steps")}}


def boot_arm(credentials, probe, say=print):
    """The boot step's watcher, for create, Resume and the switchboard's cold start alike: True when armed, False when it would not arm
    (never raises; the step records it and arms again later)."""
    def arm():
        try:
            credential_watch.arm_boot(credentials, probe)
            return True
        except Exception as exc:
            say(f"credentials after create: watcher not armed ({type(exc).__name__})")
            return False
    return arm


def _watch(create_id):
    """One finite watch that advances the flow without the page (room/create_flow.py); a failure to arm never fails the create."""
    try:
        create_flow.arm_watch(create_steps.flow_for, create_steps.STORE, create_id)
    except Exception as exc:
        print(f"create {create_id[:8]}: watch not armed ({type(exc).__name__})", flush=True)


def _record(create_id):
    try:
        record = create_steps.STORE.load(create_id)
    except create_flow.StepError as exc:
        raise Refusal(exc.status, exc.message) from None
    if record is None:
        raise Refusal(404, f"no create record {create_id}")
    return record


def create_status_core(create_id):
    """The flow's record as `view` gives it (no form, intent or applied), a pure read that advances nothing; shared by the cockpit's status route and
    the Steward's create_status (P46-13). A discarded create has no record, so its retained receipt answers (P46-12), and a discard stopped
    part-way adds its receipt as `discard`. A refusal for an unknown id is 404 by name."""
    try:
        record = _record(create_id)
    except Refusal as refusal:                              # P46-12: a discarded create has no record; its receipt answers, so a reload still shows it
        receipt = create_discard.load_receipt(create_steps.STORE, create_id) if refusal.status == 404 else None
        if receipt is None:
            raise
        return create_discard.view(receipt)
    body = create_flow.view(record)
    if record.get("discarding"):                           # a discard stopped part-way: its receipt says what and how to finish
        body["discard"] = create_discard.view(create_discard.load_receipt(create_steps.STORE, create_id) or {"create_id": create_id, "state": "pending"})
    return body


def creates_core():
    """P46-22: the Steward's `creates` read: the newest creates on disk with their full ids (create_flow.recent), so a walk can find a create it did not
    just start. A pure read; an unreadable records folder is a named 500, never an empty list."""
    try:
        return create_flow.recent(create_steps.STORE)
    except create_flow.StepError as exc:
        raise Refusal(exc.status, exc.message) from None


@machine_route
def create_status(request):
    """GET /api/rooms/create?id=<create_id>: create_status_core's answer."""
    if set(request.query) - {"id"}:
        raise Refusal(400, "/api/rooms/create takes the query key id only")
    return _answer(200, create_status_core(request.query.get("id") or ""))


def create_resume_core(server, create_id, adopt=False):
    """Shared by the cockpit's Resume route and the Steward's resume (P46-17): re-enter the flow at its first unfinished step; a failed step is
    retried. `adopt` true is the owner's explicit pass over an identifier that is not provably this create's; the Steward never passes it. A flow
    paused by start_now false starts now. -> create_flow.view of the record after the run."""
    if not isinstance(adopt, bool):
        raise Refusal(400, "adopt must be true or false")
    record = _record(create_id)
    if record.get("discarding"):
        raise Refusal(409, f"create {record['create_id']} is being discarded; repeat Discard to finish it", record["create_id"])
    from . import switchboard_preview       # imported here: switchboard_preview imports this module
    held = switchboard_preview.resume_refusal(record["create_id"])      # the preview's TSaR room starts only through its own setup; any other create is not touched
    if held:
        raise Refusal(409, held, record["create_id"])
    flow = create_steps.flow_for(record["create_id"])
    create_steps.set_boot_arm(boot_arm(server.credentials, server.fleet_rows))
    try:
        if record["form"].get("start_now", True) is not True:
            with flow.store.lock(flow.create_id):
                fresh = flow.record()
                fresh["form"]["start_now"] = True
                flow.store.save(fresh)
        record = flow.advance(resume=True, adopt=adopt)
    except create_flow.StepError as exc:
        raise Refusal(exc.status, f"{exc.message} (create {flow.create_id})") from None
    if create_flow.outcome(record) in ("running", "waiting"):
        _watch(record["create_id"])
    return create_flow.view(record)


@machine_route
def create_resume(request):
    """POST /api/rooms/create/resume {create_id, adopt?}: create_resume_core's view."""
    body = _body(request, "/api/rooms/create/resume", {"create_id", "adopt"}, {"create_id"})
    return _answer(200, create_resume_core(request.server, body["create_id"], body.get("adopt", False)))


def _trash_folder(project_dir, create_id):
    """P46-18: a discarded create's project folder into the Steward workspace's trash/ (the builtin Steward's project_dir, never this process's
    config.PROJECT_DIR), by the trash broker, which proves the folder itself."""
    return trash.move_created(project_dir, create_id, service.lookup(service.ID)["project_dir"])


def _request_delete(server, entry):
    """P46-18: the one delete request for `entry`, filed (or, once any request names it, found) on the composed Steward runtime's own broker as the Steward, so the owner's single answer
    (Desk or phone) is the only permanent delete. No general Delete power: it names one entry the broker itself re-proves. A standalone
    switchboard, or a Steward that is not up, files nothing and says so."""
    return _delete_broker(server).file_once(roomconfig.STEWARD_ID, entry)


def _delete_broker(server):
    """The composed Steward runtime's own delete broker, or a RuntimeError saying it is not running here."""
    host = getattr(server, "host", None)
    broker = host.delete_broker() if host is not None else None
    if broker is None:
        raise RuntimeError("the Steward's delete broker is not running here")
    return broker


def _request_home_delete(server, home, create_id):
    """P46-20 B: the one delete request for a retired room home a Create made, filed (or, once any request names it, found) on the Steward's own
    broker; the owner's single answer deletes it in place. The broker re-proves the home itself (retired, no live row, this create's stamp). The
    caller passes the proved receipt's path, never a request field."""
    return _delete_broker(server).file_home_once(roomconfig.STEWARD_ID, home, create_id)


def _confirm_gone(credentials, row):
    """The cleanup unregister_core does, for a room that left the registry before a Discard proved it: `row` is the receipt's own {id, port,
    room_home, project_dir}. Refuses a room that is registered (unregister is its path). Each part is idempotent and answers in unregister_core's
    words, so create_discard._residuals judges it: tasks removed|absent, credential revoked|absent or "NOT revoked: ...", the link revoked with
    nothing left. A part that cannot be confirmed is named in the answer, never raised; no other room's files are reachable from this."""
    room_id = row["id"]
    with room_tasks.exclusive(room_id):
        try:
            if registry.load().get(room_id) is not None:
                raise Refusal(409, f"room {room_id} is registered; unregister it, this is only for a room that is already gone")
        except registry.RegistryError as exc:
            raise Refusal(503, f"the room registry will not read: {exc}") from None
        tasks = _tasks_removed(row)
        try:
            link = steward_link.Links(credentials).revoke(room_id, gone_home=row["room_home"])
        except switchboard_creds.CredentialError as exc:
            link = {"state": f"NOT revoked: {exc}", "left": []}
        return {"tasks": tasks, "credential": _revoked(room_id, credentials, row["room_home"]), "steward_link": link}


def _discard_deps(server):
    return create_discard.Deps(lambda room_id: unregister_core(server.credentials, room_id), Refusal, room_tasks.status, IDLE_TASK_STATES,
                               steward_link.Links(server.credentials), trash=_trash_folder, request=lambda entry: _request_delete(server, entry),
                               confirm=lambda row: _confirm_gone(server.credentials, row),
                               home_request=lambda home, create_id: _request_home_delete(server, home, create_id))


def create_discard_core(server, create_id):
    """P46-12 Phase 1, shared by the cockpit's route and the Steward's discard (P46-13): unwind a stuck or failed create's registrations on an
    INACTIVE room that is provably this create's, through unregister_core; the folder, canon group, GitHub repo and pushed commit are named,
    never touched (room/create_discard.py). -> the receipt: {create_id, room_id, outcome: discarded | discarded_partial | discarded_interrupted,
    residuals, kept}. A repeat finishes a discard that stopped part-way; a final receipt's repeat returns the same receipt."""
    try:
        return create_discard.discard(create_steps.STORE, create_id, _discard_deps(server))
    except create_flow.StepError as exc:
        raise Refusal(exc.status, exc.message, create_id) from None


@machine_route
def create_discard_route(request):
    """POST /api/rooms/create/discard {create_id}: create_discard_core's receipt."""
    body = _body(request, "/api/rooms/create/discard", {"create_id"})
    return _answer(200, create_discard_core(request.server, body["create_id"]))


@machine_route
def create(request):
    body = _body(request, "/api/rooms/create", CREATE_FIELDS, {"display_name", "project_dir"})
    return _answer(200, create_core(body, request.server.credentials, request.server.fleet_rows))


def hide_core(room_id, hidden):
    """Set one room's hidden flag, shared by the cockpit's machine route and the Steward's route. -> the registry row as written."""
    _entry(room_id)
    if not isinstance(hidden, bool):
        raise Refusal(400, "hidden must be true or false")
    try:
        return registry.set_hidden(room_id, hidden)
    except ValueError as exc:
        raise Refusal(400, str(exc)) from None
    except OSError as exc:
        raise Refusal(500, f"room registry was not written: {exc}") from None


def configure_core(room_id, display_name, canon_foundation):
    """The registry half of the old configure: display name and next-ignition canon. Theme and the room's own name stay in its cockpit.
    Shared like hide_core. -> the registry row as written."""
    _entry(room_id)
    try:
        name, foundation = registry.preflight_configure(room_id, display_name, canon_foundation)
        return registry.configure(room_id, name, foundation)
    except ValueError as exc:
        raise Refusal(400, str(exc)) from None
    except OSError as exc:
        raise Refusal(500, f"room registry was not written: {exc}") from None


@machine_route
def hide(request):
    body = _body(request, "/api/rooms/hide", {"id", "hidden"})
    return _answer(200, {"room": hide_core(body["id"], body["hidden"])})


@machine_route
def configure(request):
    body = _body(request, "/api/rooms/configure", {"id", "display_name", "canon_foundation"})
    return _answer(200, {"room": configure_core(body["id"], body["display_name"], body["canon_foundation"]), "canon_effect": "next ignition"})


def _revoked(room_id, creds, room_home):
    """Both copies of the room's credential go; the removed row's home is passed because the registry no longer has it."""
    try:
        return creds.revoke_room(room_id, room_home)
    except switchboard_creds.CredentialError as exc:
        return f"NOT revoked: {exc}"


LINK_GONE = " Its steward link was already revoked; the row remains or is unconfirmed, so the fleet pass issues its link again if it stays."


def _link_revoked(room_id, creds):
    """The room's steward link, revoked while its row still exists (Links.revoke needs both ends registered). A verifier that
    stays, or a link that cannot be revoked, refuses the unregister: a re-registered id would otherwise revive the old token's
    authority (P23-26). A presenter left behind is reported, not refused. -> None for the steward room itself."""
    if room_id == service.ID:
        return None
    try:
        out = steward_link.Links(creds).revoke(room_id)
    except switchboard_creds.CredentialError as exc:
        raise Refusal(409, f"room {room_id} stays registered: its steward link was not revoked ({exc})") from None
    stuck = sorted({"steward_in", "room_in"} & set(out["left"]))
    if stuck:
        raise Refusal(409, f"room {room_id} stays registered: its steward link verifier did not go ({', '.join(stuck)})")
    return out


def _tasks_removed(row):
    """The removed room's own run task and restart helper, taken down while the lifecycle lock is held. The row is already gone, so a
    failure is the answer's word, never a refusal: "NOT removed: ..." for both, and the orphan task is the leftover. No rollback is implied."""
    try:
        return room_tasks.remove_tasks(row)
    except (room_tasks.RoomTaskError, OSError, ValueError) as exc:
        return {"run": f"NOT removed: {exc}", "helper": f"NOT removed: {exc}"}


def _seats_left(entry):
    """P46-21: the room's surviving seat processes, read fresh (room_stop.seats_left). A read that fails is a refusal, never an empty answer."""
    try:
        left = room_stop.seats_left(entry, room_tasks.proof_many([entry]))
    except (room_tasks.RoomTaskError, ValueError, OSError) as exc:
        raise Refusal(409, f"room {entry['id']}: its seat processes could not be read ({exc}); nothing is changed") from None
    if left:
        raise Refusal(409, f"room {entry['id']} still has seat processes running ({', '.join(left[:6])}); Stop the room first, which ends them")


def unregister_core(credentials, room_id):
    """Drop one registry row, shared by the cockpit's machine route and the Steward's route. Its files and home stay; its run task and
    restart helper are removed (exact installed form, neither Running, each read back).
    Allowed only while a FRESH task-and-port read proves the room down and none of its seat processes (room_stop's census, and its recorded
    Codex app-servers) is running; any unproved state and any lifecycle operation in flight refuse by name. Its steward link is revoked
    first, under the same lock, and a verifier that stays refuses the unregister. Then both credential copies
    are deleted (the switchboard's verifier and the room's own, under the removed row's home).
    -> {room, credential, steward_link, tasks, note}: the row is already gone when `credential` reads "NOT revoked: ..." or the link left a file."""
    entry = _entry(room_id)
    if room_id == "tsar":
        raise Refusal(403, "tsar is the product's own room and cannot be unregistered")
    link = None
    try:
        with room_tasks.exclusive(room_id):
            status = room_tasks.status(room_id)
            if status.get("up") is not False or status.get("occupied") is not False or status.get("error") \
                    or status.get("task_state") not in IDLE_TASK_STATES:
                raise Refusal(409, f"room {room_id} is not provably down (up={status.get('up')!r}, "
                                   f"occupied={status.get('occupied')!r}, task {status.get('task_state')!r}, "
                                   f"error={status.get('error')!r}); stop it and try again")
            _seats_left(entry)
            blocked = registry.peer_blocker(room_id, registry.load())      # before the link goes: remove() refuses the same case
            if blocked:
                raise Refusal(409, blocked)
            link = _link_revoked(room_id, credentials)
            removed = registry.remove(room_id)
            tasks = _tasks_removed(removed)
    except (ValueError, RuntimeError) as exc:
        raise Refusal(409, str(exc) + (LINK_GONE if link else "")) from None
    except OSError as exc:
        raise Refusal(500, f"room registry was not written: {exc}" + (LINK_GONE if link else "")) from None
    return {"room": removed, "credential": _revoked(room_id, credentials, removed["room_home"]),
            "steward_link": link, "tasks": tasks, "note": "registration removed; files kept; the scheduled tasks' outcome is in `tasks`"}


def _retire_created(server, row):
    """P46-20: a room this Create flow made (its home carries a create stamp) has its project folder retired after the unregister: moved to the
    Steward's trash with the owner's one delete request (create_discard.retire proves it all). -> the receipt view, {create_id, refused} when it could
    not be done, None for a room no Create made. The unregister already happened, so nothing here raises."""
    create_id = create_steps.read_stamp(row["room_home"])
    if not isinstance(create_id, str) or not create_flow.CREATE_ID.fullmatch(create_id):
        return None
    try:
        return create_discard.retire(create_steps.STORE, create_id, _discard_deps(server))
    except create_flow.StepError as exc:
        return {"create_id": create_id, "refused": exc.message, "status": exc.status}


def unregister_retiring(server, room_id):
    """unregister_core, then the retire step for a Create-made room (the cockpit's route and the Steward's op). The answer carries `created`:
    the receipt view, a refusal {refused, status} with its reason (the status is reported with the refusal, and an incomplete retire is not proof of no effect;
    Discard {create_id} repeats it), or None. When the folder was moved, the `note` says so: "files kept" would be false."""
    answer = unregister_core(server.credentials, room_id)
    created = _retire_created(server, answer["room"])
    moved = ((created or {}).get("folder") or {}).get("outcome") == "trashed"
    note = answer["note"].replace("files kept", "home kept; the project folder was moved to the Steward's trash (see `created` for its delete request)") if moved else answer["note"]
    return {**answer, "note": note, "created": created}


@machine_route
def unregister(request):
    body = _body(request, "/api/rooms/unregister", {"id"})
    return _answer(200, unregister_retiring(request.server, body["id"]))


def _arm(kind, *args):
    """Arm the credential-readiness watcher (P21-60 S2). An accepted Start or Restart never fails because of it."""
    try:
        getattr(credential_watch, kind)(*args)
    except Exception as exc:
        print(f"credentials after {kind}: watcher not armed ({type(exc).__name__})", flush=True)


DONE = {"start": "started", "stop": "stopped", "park": "parked", "restart": "restarted", "hide": "hidden", "configure": "configured", "unregister": "unregistered",
        "move_home": "moved", "move_home_undo": "moved back", "mode": "given a new mode"}


def refuse_steward_port(entry, action):
    """Never a lifecycle op on the Steward's own port, whatever id the row carries; this route runs inside the Steward host."""
    if entry["port"] == service.PORT:
        raise Refusal(409, f"room {entry['id']} is on the Steward's own port {service.PORT}; it cannot be {DONE[action]} from here")


def _lifecycle_locked(action, entry, answered):
    """The step of a start or stop that runs INSIDE the room's lifecycle lock (the caller holds room_tasks.exclusive): run_lifecycle, Park
    and Wake share it, so none forks the Stop path. A stop drains a live daemon's seats first (P45-10: OC last; a seat that won't leaves the
    listener up), stops the task, reaps seat processes and requires the six-check proof. -> (proof, reaped), both None for a start."""
    proof = reaped = None
    if action == "stop" and answered.get("up"):
        try:
            switchboard_drain.drain(entry["id"])
        except switchboard_drain.DrainRefused as exc:
            raise Refusal(409, str(exc)) from None
    getattr(room_tasks, action)(entry["id"])
    if action == "stop":
        reaped = _reap_seats(entry)
        proved, proof = _proved_stopped(entry)
        if not proved:
            raise Refusal(409, f"room {entry['id']} was told to stop but is not proved stopped ({proof}); check the room, Start re-enables it"
                               + (f"; seat processes: {'; '.join(reaped)}" if reaped else ""))
    return proof, reaped


def run_lifecycle(server, action, room_id):
    """One start, stop or restart of a registered room, shared by the cockpit's machine routes and the Steward's route.
    A stop holds the room's lifecycle lock through the stop AND the six-check proof, and answers `stopped` with that proof only when
    it holds; a stop whose proof fails is a named 409 (the room may be down with its task Disabled; Start re-enables it).
    -> (status, body, boot_id the room answered with before). Refusals raise Refusal."""
    entry = _entry(room_id)
    refuse_steward_port(entry, action)
    answered = _on_its_port(entry)
    before = answered.get("boot_id")
    credentials, probe = server.credentials, server.fleet_rows
    proof = None
    if action == "start" and parked.read(entry)[0] is not None:
        return wake_core(server, entry)                            # Start IS Wake: a parked room's letters and marker are settled in the same scope
    try:
        if action == "restart":
            launched = room_tasks.launch_restart(entry["id"])
            _arm("arm_restart", entry["id"], entry["port"], launched["op_id"], before, credentials, probe)
            return 202, {"restarting": True, "op_id": launched["op_id"], "room": entry}, before
        with room_tasks.exclusive(entry["id"]):
            proof, reaped = _lifecycle_locked(action, entry, answered)
    except (ValueError, RuntimeError) as exc:
        raise Refusal(409, str(exc)) from None
    except OSError as exc:
        raise Refusal(500, str(exc)) from None
    if action == "start":
        _arm("arm_start", entry["id"], entry["port"], credentials, probe)
    if action == "stop":
        return 200, {"room": entry, "stopped": True, "proof": proof, **({"seats_ended": reaped} if reaped else {})}, before
    return 200, {"room": entry}, before


def _reset_view(reset):
    return {"removed": len(reset["removed"]), "failed": [{"file": name, "why": why} for name, why in reset["failed"]]}


def _state_export(room_id):
    """The target room's own `state` export (the read the drain makes): its data, or a named refusal. Nothing has changed when this raises."""
    try:
        status, answer, _ = steward_link.call(room_id, "state")
    except steward_link.StewardLinkError as exc:
        raise Refusal(409, f"Not parked: room {room_id}'s state could not be read ({exc.kind}: {exc}); nothing was changed") from None
    data = answer.get("data") if isinstance(answer, dict) else None
    if status != 200 or not isinstance(data, dict):
        raise Refusal(409, f"Not parked: room {room_id}'s state export answered {status} without data; nothing was changed")
    return data


def park_core(server, room_id, by="jake"):
    """P55-9 S2: park a running Dormant room: stop it through the SAME guarded path as Stop, then mark it parked and reset its letters' retry
    records, so the switchboard holds its letters instead of failing them. The room's lifecycle lock and its letter lock are taken FIRST, in
    that order, before the gate or any stop: a busy letter lock (switchboard_letters.DestBusy) refuses and changes nothing. Under both:
    the room's park gate (parked.gate_refusal on its `state` export: Dormant, and nothing busy or unreadable), the drain, stop, reap and
    six-check proof (_lifecycle_locked), the marker (written and READ BACK), the reset (this thread holds the letter lock). A drain refusal
    leaves the daemon up with no marker; a stop that is not proved leaves no marker; a marker whose write or readback fails leaves the room STOPPED
    and says NOT parked only when no marker file is on disk (else the marker is UNCONFIRMED: the file may be valid and delivery honours it); a reset that leaves files leaves the room parked, and names them. The gate is a snapshot, not a barrier.
    -> (status, body, boot_id the room answered with before). Refusals raise Refusal."""
    from . import switchboard_letters as letters       # letters imports this module's Refusal, so the import cannot sit at the top
    entry = _entry(room_id)
    refuse_steward_port(entry, "park")
    receipt, begun = secrets.token_hex(16), False
    try:
        with room_tasks.exclusive(room_id), letters.dest_lock(room_id):
            answered = _on_its_port(entry)
            if answered.get("up") is not True:
                raise Refusal(409, f"Not parked: room {room_id} is not running; Park stops a running Dormant room. Nothing was changed")
            data = _state_export(room_id)
            if (why := parked.gate_refusal(data)) is not None:
                raise Refusal(409, f"{why}. Nothing was changed")
            try:
                seated = parked.seated_rows(data)
                parked.validate({"v": 1, "room": room_id, "parked_at": 1, "by": by, "receipt": receipt, "proof": "-", "mode": "dormant",
                                 "seated": seated}, room_id)                # the whole marker is known good BEFORE anything stops
            except ValueError as exc:
                raise Refusal(409, f"Not parked: the marker could not be built from the room's seats ({exc}). Nothing was changed") from None
            begun = True
            proof, reaped = _lifecycle_locked("stop", entry, answered)
            try:
                marker = parked.write(entry, by=by, receipt=receipt, proof=proof, mode="dormant", seated=seated)
            except (ValueError, OSError) as exc:
                target = parked.path(entry)                 # write may have replaced the file before its readback failed: say only what is observed
                if target is None or not target.exists():
                    raise Refusal(409, f"room {room_id} is STOPPED ({proof}) but NOT parked: no park marker is on disk ({exc}); its letters are "
                                       "not held. Start it and Park again") from None
                raise Refusal(409, f"room {room_id} is STOPPED ({proof}) and its park marker is UNCONFIRMED ({exc}): a {parked.NAME} is on disk and "
                                   "delivery holds letters while it reads as valid. Retry records were not reset. Check the file: if it "
                                   "reads as valid, Start (Wake) settles it; otherwise delete it, then Start it and Park again") from None
            reset = letters.reset_tries_locked(room_id)
    except (ValueError, RuntimeError) as exc:           # DestBusy and a lifecycle operation in flight are RuntimeErrors: both before any change
        raise Refusal(409, f"room {room_id}: {exc}; the stop had begun, so check the room (Start re-enables it)" if begun
                      else f"Not parked: {exc}. Nothing was changed") from None
    except OSError as exc:
        raise Refusal(500, f"room {room_id}: {exc}; the stop had begun, so check the room (Start re-enables it); a park marker may be on "
                           "disk" if begun else str(exc)) from None
    body = {"room": entry, "parked": marker, "stopped": True, "proof": proof, "reset": _reset_view(reset),
            **({"seats_ended": reaped} if reaped else {})}
    if reset["failed"]:
        body["note"] = (f"parked, but {len(reset['failed'])} retry record(s) were not removed ({', '.join(n for n, _ in reset['failed'])}); "
                        "Wake clears them before it clears the marker")
    return 200, body, answered.get("boot_id")


def _letters_after(row):
    """What happens to a marked room's letters given its probe row: delivery's three cases (switchboard_delivery.deliver_one), where a clean
    down probe, or one with no answer that carries `parked`, holds them."""
    if row.get("up") is True:
        return "it answers, so readers ignore the marker and its letters are delivered meanwhile"
    if row.get("error") is None or row.get("parked"):
        return "it is not answering, so its letters stay held"
    return f"its probe failed ({row['error']}), so its letters are counted as failures until it answers"


def wake_core(server, entry):
    """P55-9 S2: Start of a room whose marker is valid. ONE lifecycle scope with the room's letter lock held the whole way, so no delivery can
    reuse an old retry record before it is reset: start the room (the same step as Start), require it to answer with a boot id, reset the
    retry records (this thread holds the lock), and only after a COMPLETE reset clear the marker. A room already up (a stale marker) skips
    the start and settles the letters and the marker the same way. Partial states are named from what was observed: no such answer = marker
    kept (letters held while the port refuses or gives no answer; any other probe error counts them as failures; an answering room's marker is
    ignored); reset incomplete = room up, marker kept, names the files (Wake again); marker will not clear = room up, letters free, marker
    stale and ignored; a start that raises = marker kept. Success after a start says only that the room answers, and where to start seats
    from (the room's page, or ask Stew). -> (status, body, boot_id before)."""
    from . import switchboard_letters as letters       # see park_core
    room_id, credentials, probe = entry["id"], server.credentials, server.fleet_rows
    try:
        with room_tasks.exclusive(room_id), letters.dest_lock(room_id):
            answered = _on_its_port(entry)
            before = answered.get("boot_id")
            if answered.get("up") is not True:
                _lifecycle_locked("start", entry, answered)
                _arm("arm_start", room_id, entry["port"], credentials, probe)
                after = _on_its_port(entry)
                if after.get("up") is not True or not after.get("boot_id") or after.get("boot_id") == before:
                    raise Refusal(409, f"room {room_id} was started but does not answer as a new boot (up={after.get('up')!r}, "
                                       f"boot={after.get('boot_id')!r}); the marker is kept and {_letters_after(after)}. Wake again or check "
                                       "the room")
                fresh = True
            else:
                after, fresh = answered, False
            reset = letters.reset_tries_locked(room_id)
            if reset["failed"]:
                raise Refusal(409, f"room {room_id} is UP, but {len(reset['failed'])} letter retry record(s) were not removed "
                                   f"({', '.join(n for n, _ in reset['failed'])}); it stays marked parked (an up room's letters are delivered "
                                   "meanwhile). Wake again")
            try:
                parked.clear(entry)
            except OSError as exc:
                raise Refusal(500, f"room {room_id} is UP and its letters are free, but its park marker will not clear ({exc}); readers ignore "
                                   "it while the room is up. Wake again") from None
    except (ValueError, RuntimeError) as exc:           # the marker is cleared last, so anything raised here leaves it
        raise Refusal(409, f"{exc}; its park marker was not cleared (Wake again)") from None
    except OSError as exc:
        raise Refusal(500, f"{exc}; its park marker was not cleared (Wake again)") from None
    note = (f"{room_id} answers after Start; start seats from its page or ask Stew" if fresh
            else f"{room_id} was already up (its marker was stale); its seats were not read or changed")
    return 200, {"room": entry, "woke": True, "boot_id": after.get("boot_id"), "reset": _reset_view(reset), "note": note}, before


def _reap_seats(entry):
    """P46-21: after a stop, end the room's surviving seat processes (room_stop.reap_seats). -> a line per process looked at, or one line saying
    why none ran (the stopped proof, read fresh after it, still decides). A seat read that fails is a named 409 whatever that proof says:
    nothing was ended and no survivor was ruled out."""
    try:
        done, skipped = room_stop.reap_seats(entry, room_tasks.proof_many([entry]))
    except (room_tasks.RoomTaskError, ValueError, OSError) as exc:
        raise Refusal(409, f"room {entry['id']} was told to stop: daemon stop step completed; task Disabled; seat census unreadable ({exc}); "
                           "this reap ended no seats; stopped state not proved; check the room, Start re-enables it") from None
    return done or ([f"seat processes were not ended: {skipped}"] if skipped else [])


def _proved_stopped(entry):
    """room_stop's six-check proof for one registered room, read fresh: (True, evidence) | (False, why). A failed read is no proof."""
    try:
        row = switchboard.prove_stopped([switchboard.room_row(entry)], {entry["id"]: entry})[0]
    except Exception as exc:                  # noqa: BLE001 - named, and never a pass
        return False, f"the stopped-room read failed ({type(exc).__name__}: {exc})"
    return (True, row["stopped_why"]) if row.get("stopped") is True else (False, row.get("stopped_why") or "the room is not down")


STARTED_AGAIN = "the room was started again"


def _started_again(room_id):
    """Best-effort start after a refused or rolled-back move, so the room is not left Disabled. -> a short word for the answer."""
    try:
        room_tasks.start(room_id)
    except (RuntimeError, OSError, ValueError) as exc:
        return f"the room could not be started again ({exc}); its state is unconfirmed"
    return STARTED_AGAIN


def move_home_core(server, room_id, back_to=None):
    """P36-17: move one registered room's home to %LOCALAPPDATA%\\TSaR\\rooms\\<id> (or, with `back_to`, back to a retired home that is
    gone from disk), shared by the Steward's route. The target is never a caller's path on a forward move. Under the room's lifecycle
    lock: stop it, prove it stopped immediately before the rename (registry.move_home: a failed or ambiguous check, or a rename that
    fails on an open handle, moves nothing), rename and flip the row in one registry write, re-point its two scheduled tasks, start it.
    A refusal before the rename starts the room again. A task migration that fails undoes the rename and the row and starts the room.
    A start that fails after a good move leaves the room stopped and says so (the answer's `started`); a rename-back is lossless, so
    the undo op can follow. -> {room, from, to, tasks, started, proof, boot_id_before}."""
    entry = _entry(room_id)
    refuse_steward_port(entry, "move_home_undo" if back_to else "move_home")
    back = back_to is not None
    try:
        old, new = registry.check_move(room_id, back_to if back else registry.default_home(room_id), back=back)
    except registry.RegistryError as exc:
        raise Refusal(409, str(exc)) from None
    try:
        with room_tasks.exclusive(room_id):
            answered = _on_its_port(entry)
            before = answered.get("boot_id")
            if (text := parked.refusal(entry, answered.get("up"), "move its home")) is not None:
                raise Refusal(409, f"{text}. Nothing was moved")              # before the stop: a parked room is not woken by a move
            try:
                room_tasks.stop(room_id)
            except (RuntimeError, OSError, ValueError) as exc:      # ValueError: room_tasks reads the registry (RegistryError)
                raise Refusal(409, f"room {room_id} did not stop, nothing moved ({exc}); {_started_again(room_id)}") from None
            try:
                row, evidence = registry.move_home(room_id, new, lambda current: _proved_stopped(current), back=back)
            except (registry.RegistryError, OSError) as exc:      # an OSError here (makedirs, or a write rolled back) moved nothing either
                raise Refusal(409, f"{exc}; {_started_again(room_id)}") from None
            try:
                tasks = room_tasks.migrate_tasks(room_id, old)
            except (RuntimeError, OSError, ValueError) as exc:       # ValueError: room_tasks reads the registry (RegistryError)
                try:
                    registry.move_home(room_id, old, lambda current: _proved_stopped(current), back=not back)
                except (registry.RegistryError, OSError) as undo:
                    raise Refusal(500, f"room {room_id} moved to {new} but its tasks did not follow ({exc}) and the move could not be "
                                       f"undone ({undo}); the room is stopped, the row says {new}") from None
                # migrate_tasks writes the run task, then the helper, so a failure can leave the run task on the new home's form, which
                # EnsureTask refuses to start against the old row. Both go back to the old row (its readback is the proof) before the start.
                try:
                    room_tasks.migrate_tasks(room_id, new)
                    restored = "its tasks were put back"
                except (RuntimeError, OSError, ValueError) as again:
                    restored = f"its tasks could not be put back ({again})"
                begun = _started_again(room_id)
                good = restored == "its tasks were put back" and begun == STARTED_AGAIN
                raise Refusal(409 if good else 500, f"room {room_id}: its tasks did not follow ({exc}); the move was undone; {restored}; {begun}") from None
            started = "ok"
            try:
                room_tasks.start(room_id)
            except (RuntimeError, OSError, ValueError) as exc:
                started = f"failed: {exc}"
            else:
                _arm("arm_start", room_id, row["port"], server.credentials, server.fleet_rows)
                try:
                    after = _on_its_port(row)
                except Refusal as probe:                  # the move has landed: a bad probe is a non-ok `started`, not a refused move
                    started = f"started but the probe failed ({probe.message})"
                else:
                    if after.get("up") is not True or not after.get("boot_id") or after.get("boot_id") == before:
                        started = f"started but the room does not answer as a new boot (up={after.get('up')!r}, boot={after.get('boot_id')!r})"
    except RuntimeError as exc:                  # a lifecycle operation already in flight
        raise Refusal(409, str(exc)) from None
    except OSError as exc:
        raise Refusal(500, str(exc)) from None
    return {"room": row, "from": old, "to": new, "tasks": tasks, "started": started, "proof": evidence, "boot_id_before": before}


@machine_route
def park(request):
    body = _body(request, "/api/rooms/park", {"id"})
    status, answer, _ = park_core(request.server, body["id"])
    return _answer(status, answer)


def _lifecycle(action):
    @machine_route
    def run(request):
        body = _body(request, f"/api/rooms/{action}", {"id"})
        status, answer, _ = run_lifecycle(request.server, action, body["id"])
        return _answer(status, answer)
    run.__name__ = action
    return run


def live_receipt(entry):
    """The helper's durable record of the room's latest restart, and what answers on its port now: {receipt, live}."""
    live = None
    try:
        identity = local_http.identity(entry["port"])
        if identity is not None:
            live = {"room_id": identity.get("room_id"), "boot_id": identity.get("boot_id")}
    except (OSError, ValueError, AttributeError):
        pass                                          # the room is not answering: live reads null
    return {"receipt": room_tasks.read_receipt(entry["id"]), "live": live}


@machine_route
def restart_receipt(request):
    """The helper's durable record of the room's latest restart, and what answers on its port now."""
    return _answer(200, live_receipt(_entry(request.query.get("id") or "")))


def _gh():
    """The one gh client the Create form's account line uses: a neutral cwd, never a repo (patched by a test)."""
    return gh_remote.product_gh(str(registry.machine_path().parent), str(resolve.gh_config_dir()))


def gh_account_core():
    """P46-5 (b), shared by the cockpit's machine route and the Steward's (P46-13): the GitHub account the daemon's gh would act as, so the Create
    form shows it before the owner clicks Create and posts it back as `gh_confirm`, and the Steward passes it the same way. One read-only G2: no token,
    path or gh output beyond the login and where gh's credential comes from. -> {login, credential}. A failure is a named 409 (gh_missing,
    gh_not_logged_in, gh_timeout, gh_read_failed), never an empty login."""
    try:
        login = _gh().login()
    except gh_remote.GhError as exc:
        raise Refusal(409, f"{exc.name}: {exc.detail}") from None
    return {"login": login, "credential": gh_remote.credential_source()}


@machine_route
def gh_account(request):
    """GET /api/rooms/gh_account: gh_account_core's answer for the Create form."""
    if request.query:
        raise Refusal(400, "/api/rooms/gh_account takes no query")
    return _answer(200, gh_account_core())


def accounts_core():
    """orch 990315, shared by the cockpit's machine route and the Steward's op=accounts (orch#363): the push broker's enrolled accounts,
    {accounts: [{label, owner}]}, read in-process through this host's own Steward push client (push_step.step_call; a standalone switchboard
    has none). Label and owner only, whatever the broker answers; anything else, or an unreadable list, is a named 502, never an empty list."""
    try:
        status, body, _ = push_step.step_call(steward.ROOM_ID, "accounts", {})
    except steward_link.StewardLinkError as exc:
        raise Refusal(502, f"accounts: {exc.kind}: {exc}"[:200]) from None
    rows = body.get("accounts") if status == 200 and isinstance(body, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) and set(r) == {"label", "owner"} and all(isinstance(v, str) for v in r.values()) for r in rows):
        raise Refusal(502, f"accounts: the steward room answered {status} with no usable account list")
    return {"accounts": rows}


@machine_route
def accounts(request):
    """orch 990315: GET /api/rooms/accounts -> accounts_core's answer, for the Create form's dropdown."""
    if request.query:
        raise Refusal(400, "/api/rooms/accounts takes no query")
    return _answer(200, accounts_core())


PROJECT_FIELDS = ("id", "display_name", "arc", "port", "hidden", "canon_foundation")


@machine_route
def projects(request):
    """The Projects page's list: each registered room's editable row (canon foundation included) with its probe. It carries no
    project_dir and no room_home: the page does not need them."""
    try:
        entries = registry.load()
    except registry.RegistryError as exc:
        raise Refusal(500, f"registry: {exc}") from None
    probes = {row["id"]: row for row in switchboard.rooms(skip_unlistened=True)}
    return _answer(200, {"projects": [
        {**{field: entry.get(field) for field in PROJECT_FIELDS},
         **{field: probes.get(entry["id"], {}).get(field) for field in ("up", "boot_id", "code_ref", "error", "boot_failure", "parked")}}   # a row added mid-read has no probe
        for entry in entries.values()]})


def _flow_on(doc, root):
    """P49-27: the create_id of the one existing flow on `root`, or None when there is none. The file's own create_id wins; otherwise every
    record on disk is read (create_flow.recent() is capped at 20 and has no form). A record or form that will not read, and two flows on one
    folder, are BundledError by name: the seed makes no second flow over a doubt."""
    store = create_steps.STORE
    if doc["create_id"]:
        if store.load(doc["create_id"]) is None:
            raise bundled_room.BundledError(f"create record {doc['create_id']} is not there")
        return doc["create_id"]
    try:
        names = [entry.name for entry in store.folder().iterdir()]
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise bundled_room.BundledError(f"the create records will not list ({type(exc).__name__})") from None
    found = []
    for name in sorted(names):
        create_id = name[:-len(".json")] if name.endswith(".json") else ""
        if not create_flow.CREATE_ID.fullmatch(create_id):
            continue
        try:
            record = store.load(create_id)
            folder = record["form"]["project_dir"]
            if not record.get("discarding") and registry.same_path(folder, root):
                found.append(create_id)
        except (create_flow.StepError, registry.RegistryError, KeyError, TypeError):
            raise bundled_room.BundledError(f"create record {create_id} will not read") from None
    if len(found) > 1:
        raise bundled_room.BundledError(f"more than one create is on the product clone: {', '.join(found)}")
    return found[0] if found else None


def _seed(server, say):
    doc = bundled_room.load()
    if doc is None or doc["state"] != "pending":
        return say(f"bundled room: {'no trigger' if doc is None else doc['state']}")
    form = bundled_room.form()
    root = form["project_dir"]
    try:
        create_id = _flow_on(doc, root)
    except bundled_room.BundledError as exc:       # a doubt is named in the file and stops the seed; the person fixes it, then arms again
        bundled_room.save("failed", doc["create_id"], str(exc))
        return say(f"bundled room: not seeded: {exc}")
    if any(registry.same_path(row["project_dir"], root) for row in registry.load().values()):
        bundled_room.save("seeded", create_id)         # the create's id too (a crash before the trigger was written left it null), so the page can follow it
        return say("bundled room: a room is already registered on the product clone")
    if create_id is not None:                     # found, never run here: rearm_creates re-armed a running one; a failed one is the person's Resume or Discard
        record = create_steps.STORE.load(create_id)
        failed = next((step["reason"] for step in record["steps"] if step["state"] == "failed"), None)
        bundled_room.save("failed" if create_flow.outcome(record) == "failed" else "seeded", create_id, failed)
        return say(f"bundled room: create {create_id[:8]} already exists ({create_flow.outcome(record)})")
    flow = create_steps.new_flow(git_step.fill_blanks(dict(form)))
    bundled_room.save("pending", flow.create_id)   # the id is on disk before the first step runs
    try:
        record = create_core(form, server.credentials, server.fleet_rows, flow=flow)
    except Refusal as refusal:
        bundled_room.save("failed", refusal.create_id, refusal.message)
        return say(f"bundled room: refused: {refusal.message}")
    bundled_room.save("seeded", flow.create_id)
    say(f"bundled room: registered room {record['room']['id']}, create {flow.create_id[:8]} {record['outcome']}")


def seed_bundled(server, say=print):
    """P49-27: once per machine, at the switchboard's start: when `bundled_room.json` is pending, register and scaffold the TSaR room on the
    person's own clone through create_core, with start_now false, so the flow reads paused and nothing starts until the person resumes it.
    Idempotent (a registered clone, or a create already on it, creates nothing), never retried by itself after a failure, and never raises:
    a named problem is one line, and only an unexpected error leaves the trigger pending for the next start."""
    try:
        _seed(server, say)
    except (bundled_room.BundledError, registry.RegistryError, create_flow.StepError) as exc:
        say(f"bundled room: not seeded: {exc}")
    except Exception as exc:
        say(f"bundled room: not seeded ({type(exc).__name__})")


@machine_route
def bundled(request):
    """GET /api/rooms/bundled: {state, create_id} of the bundled room's trigger ("none" when there is no file), so the page can show the
    seeded create's Resume. A pure read; it takes no query key."""
    if set(request.query):
        raise Refusal(400, "/api/rooms/bundled takes no query key")
    try:
        doc = bundled_room.load()
    except bundled_room.BundledError as exc:
        raise Refusal(500, str(exc)) from None
    return _answer(200, {"state": doc["state"] if doc else "none", "create_id": doc["create_id"] if doc else None})


def add_routes(register):
    register("GET", "/api/rooms/bundled", bundled, auth="machine")
    register("GET", "/api/projects", projects, auth="machine")
    for name, handler in (("create", create), ("hide", hide), ("unregister", unregister), ("configure", configure),
                          ("start", _lifecycle("start")), ("stop", _lifecycle("stop")), ("restart", _lifecycle("restart"))):
        register("POST", f"/api/rooms/{name}", handler, auth="machine")
    register("POST", "/api/rooms/park", park, auth="machine")
    register("GET", "/api/rooms/restart", restart_receipt, auth="machine")
    register("GET", "/api/rooms/gh_account", gh_account, auth="machine")
    register("GET", "/api/rooms/accounts", accounts, auth="machine")
    register("GET", "/api/rooms/create", create_status, auth="machine")
    register("POST", "/api/rooms/create/resume", create_resume, auth="machine")
    register("POST", "/api/rooms/create/discard", create_discard_route, auth="machine")
