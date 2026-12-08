"""Preview onboarding: the in-app setup of the friends preview, and the one automatic start of the bundled TSaR room.

    GET  /api/preview/setup          -> the setup status (a pure read: no write, no start, no login)
    POST /api/preview/setup/install  {provider}   -> one provider's dependency step, then the status
    POST /api/preview/setup/connect  {provider}   -> installs the provider when its CLI is missing, opens one official sign-in flow, records the
                                                     person's setup intent, then the status (the page offers Connect alone; install is the same step on its own)
    POST /api/preview/setup/repair   {}           -> re-arms a start that failed, keeping the intent, then the status

The bundled room is the existing TSaR project room, seeded paused (start_now false) by the install. This module never starts it by a
route: the person's Connect records an intent, and one owned poller starts the room through the existing Create writer
(switchboard_rooms.create_resume_core) only after the seed's first provider reads ready (signed in, and its pin where one is required).

The start is claim-before-start: `activation` moves none -> claimed in one atomic edit of the state file (the only claimant wins), then the
signed-in provider's `tsar` canon entry is registered (room/vendor_mcp; a refusal fails the claim by name) and the writer runs, then the claim settles to started or failed. So a refresh, a reopen, a second poller or a duplicate callback cannot make a
second start; a claim a crash left half-made runs the writer again, whose own steps read back before they apply (create_flow). A `failed`
claim is never retried by the poller: the person's Repair re-arms it. A room the person later stops is not started again: a started claim
is final. `resume_refusal` is the guard create_resume_core asks before it flips start_now, so the page's Resume and the Steward's resume
cannot start the room ahead of its provider either. An ordinary create is not this room and never reaches any of it.

Status and refusals carry bounded words only: provider states from room/preview_setup.probe, never CLI text, account or key text.
"""
import dataclasses
import os
import threading
import time

from . import create_flow, create_steps, jsonstore, registry
from .preview_setup import PIN_REQUIRED
from .switchboard_rooms import Refusal, _answer, _body, machine_route

PROVIDERS = ("claude", "codex")
PREFERENCES = ("claude", "codex", "both")
STATE_FILE = "preview_setup.json"                 # beside the machine registry
POLL_S, WINDOW_S, LOGIN_WINDOW_S = 5, 1800, 300  # the poller's tick and life, and how long a started sign-in reads connecting
REASON_CAP = 200

_LOGINS = {}                                      # provider -> monotonic time its last sign-in flow started (display only)
_INSTALLING = set()                               # providers whose dependency step is running now (display, and one at a time)
_INSTALL_LOCK = threading.Lock()
_POLL = {"thread": None}
_POLL_LOCK = threading.Lock()
_INFLIGHT = threading.Lock()                      # at most one run of the Create writer for the preview room


@dataclasses.dataclass
class Deps:
    """Everything outside this module the flow touches, so a test drives it with fakes."""
    probe: object                 # (provider) -> "missing_cli" | "signed_out" | "signed_in" | "failed"
    start_login: object           # (provider) -> None
    install_step: object          # (provider) -> None
    read_seed: object             # () -> {create_id, preference, first, ...} | None
    pin_ready: object             # (provider) -> bool
    resume: object                # (server, create_id) -> create_flow.view
    register: object              # (provider) -> "written" | "unchanged" | "refused: <why>": that vendor's `tsar` canon MCP entry
    errors: tuple                 # the bounded errors the calls above may raise (each carries a .hint)
    clock: object = time.monotonic


_PINS = {}                                        # (pin, exe stamp) -> bool: generating the schema takes seconds, so each answer is kept


def pin_ready(provider, verify=None):
    """Whether `provider`'s required pin holds. Claude has none. Codex's is the machine config's codex_pin, checked against the build on disk (its
    hash and the schema it generates, room.pin_codex.verify), fresh from the config each call so a pin written after this process started counts. An
    absent pin, a config that will not read or a build that disagrees is False (never an exception); the answer is kept per pin and exe stamp."""
    if provider not in PIN_REQUIRED:
        return True
    from . import machine_config, pin_codex          # imported here: both are standalone, but only a Codex check needs them
    try:
        pin = machine_config.load().get(machine_config.CODEX_PIN_KEY)
        if not pin:
            return False
        stat = os.stat(pin["exe"])
        key = (pin["exe"], pin["exe_sha256"], pin["schema_sha256"], stat.st_mtime_ns, stat.st_size)
    except (machine_config.MachineConfigError, OSError):
        return False
    if key not in _PINS:
        try:
            (verify or pin_codex.verify)()
            _PINS[key] = True
        except pin_codex.PinCodexError:
            _PINS[key] = False
    return _PINS[key]


def register_canon(provider):
    from . import vendor_mcp
    return vendor_mcp.run({provider}, flag=True)[provider]      # flag: the provider already reads signed in


def default_deps():
    from . import preview_setup, switchboard_rooms      # imported here: switchboard_rooms imports this module back
    return Deps(preview_setup.probe, preview_setup.start_login, preview_setup.install_step, preview_setup.read_seed,
                pin_ready, switchboard_rooms.create_resume_core, register_canon,
                (preview_setup.Refusal, preview_setup.Failed, preview_setup.Waiting, OSError))


def state_path():
    return registry.machine_path().parent / STATE_FILE


def _fresh(create_id):
    return {"create_id": create_id, "intent": None, "activation": "none", "reason": None, "auto": None}


def _snapshot(create_id):
    """The stored state for this create, or the empty one (a state left by another create is not this one's). A pure read."""
    data = jsonstore.load(state_path())
    return data if create_id is not None and data.get("create_id") == create_id else _fresh(create_id)


def _edit(create_id, fn):
    def apply(data):
        if data.get("create_id") != create_id:
            data.clear()
            data.update(_fresh(create_id))
        return fn(data)
    return jsonstore.update(state_path(), apply)


def _hint(exc):
    return str(getattr(exc, "hint", None) or type(exc).__name__)[:REASON_CAP]


def _is_preview(seed):
    """A preview install's seed carries the preview keys. A normal install's bundled-room file has none (they read None), and its TSaR room keeps the
    ordinary paused Create, started by its own Resume."""
    return isinstance(seed, dict) and seed.get("preference") is not None


def _seed(deps):
    """The validated seed. A named 404 when this install has none (an ordinary install), a named 500 when it reads wrongly."""
    try:
        seed = deps.read_seed()
    except deps.errors as exc:
        raise Refusal(500, f"the preview seed will not read: {_hint(exc)}") from None
    if not _is_preview(seed):
        raise Refusal(404, "this install has no preview setup")
    pref, first = seed.get("preference"), seed.get("first")
    requested = PROVIDERS if pref == "both" else (pref,)
    if pref not in PREFERENCES or first not in requested:       # first is the OC's vendor, fixed when the seed was made (Claude when Claude was selected then); a later widening keeps it
        raise Refusal(500, "the preview seed reads wrongly: its preference and first provider do not agree")
    return {"create_id": seed.get("create_id"), "preference": pref, "first": first, "requested": requested}


def provider_state(provider, deps):
    """One provider's state: installing | missing_cli | signed_out | connecting | ready | pin_mismatch | failed (+ a bounded reason when it failed)."""
    if provider in _INSTALLING:
        return {"state": "installing"}
    try:
        probed = deps.probe(provider)
        if probed != "signed_in":
            if probed == "signed_out" and deps.clock() - _LOGINS.get(provider, -LOGIN_WINDOW_S) < LOGIN_WINDOW_S:
                return {"state": "connecting"}
            return {"state": probed}
        return {"state": "ready"} if deps.pin_ready(provider) else {"state": "pin_mismatch"}
    except deps.errors as exc:
        return {"state": "failed", "reason": _hint(exc)}


def _failed_step(record):
    return next((step["step"] for step in record["steps"] if step["state"] == "failed"), None)


def _load_record(create_id):
    try:
        return create_steps.STORE.load(create_id)
    except create_flow.StepError:
        return None


def poller_alive():
    thread = _POLL["thread"]
    return thread is not None and thread.is_alive()


def status_core(deps):
    """The status as the page reads it. A pure read: nothing is written, started or signed in."""
    seed = _seed(deps)
    create_id, first = seed["create_id"], seed["first"]
    providers = {name: provider_state(name, deps) for name in seed["requested"]}
    snap, record, reason = _snapshot(create_id), None, None
    if create_id is None:
        state = "preparing"
    elif snap["activation"] == "failed":
        state, reason = "failed", snap["reason"]
    elif snap["activation"] in ("claimed", "started"):
        record = _load_record(create_id)
        outcome = create_flow.outcome(record) if record else None
        state = "failed" if outcome == "failed" else "running" if outcome == "green" else "starting"
        if state == "failed":
            reason = f"the start stopped at step {_failed_step(record)}"
    else:
        state = providers[first]["state"]
        reason = providers[first].get("reason")
        if state == "ready" and snap["intent"] and poller_alive():
            state = "starting"
    return {"create_id": create_id, "room_id": record["room_id"] if record else None, "preference": seed["preference"], "first_provider": first,
            "requested": list(seed["requested"]), "providers": providers, "intent": snap["intent"] is not None, "auto": snap.get("auto") is not None, "activation": snap["activation"], "state": state,
            "reason": reason, "repair": state == "failed" and snap["activation"] != "none", "navigate": state == "running"}


def _need_provider(seed, provider):
    if provider not in seed["requested"]:
        raise Refusal(400, f"provider must be one of {list(seed['requested'])}")


def _install(provider, deps):
    """One provider's dependency step, one at a time per provider; status reads `installing` while it runs. A refusal or failure of the step is a named 409."""
    with _INSTALL_LOCK:
        if provider in _INSTALLING:
            raise Refusal(409, f"{provider} is already installing")
        _INSTALLING.add(provider)
    try:
        deps.install_step(provider)
    except deps.errors as exc:
        raise Refusal(409, f"install {provider}: {_hint(exc)}") from None
    finally:
        _INSTALLING.discard(provider)


def install_core(provider, deps):
    seed = _seed(deps)
    _need_provider(seed, provider)
    _install(provider, deps)
    return {"installed": provider, **status_core(deps)}


def _claim_auto(create_id):
    """The one automatic Connect of this setup: claimed durably, in one atomic edit, before any install or sign-in, so a refresh, a second cockpit page or a
    host restart never opens a second sign-in. True only for the caller that claimed it, and only while the person has pressed nothing and nothing started."""
    won = []
    def take(data):
        if data.get("auto") is not None or data["intent"] is not None or data["activation"] != "none":
            return False
        data["auto"] = {"ts": time.time()}
        won.append(True)
    _edit(create_id, take)
    return bool(won)


def connect_core(server, provider, deps, auto=False):
    """Connect owns the whole provider path: the dependency step when the CLI is missing, then one official sign-in flow, then the person's intent and the
    poller. Nothing starts here: the poller does, once the first provider is ready. A pin (Codex) is Setup's, written before the host starts; Connect only checks it.
    `auto` is the cockpit's first-open Connect for the first provider (Setup's wizard recorded the person's choice): it runs at most once per setup, and a
    claim that was already taken, an intent already recorded or a start already made answers the status and does nothing. A retry or the second provider is a plain Connect."""
    seed = _seed(deps)
    _need_provider(seed, provider)
    if seed["create_id"] is None:
        raise Refusal(409, "the TSaR room is not seeded yet; try again in a moment")
    if auto:
        if provider != seed["first"]:
            raise Refusal(400, f"an automatic connect is for the first provider, {seed['first']}")
        if not _claim_auto(seed["create_id"]):
            return {"connected": None, **status_core(deps)}
    state = provider_state(provider, deps)["state"]
    if state == "missing_cli":                                 # Connect owns the install too: no separate step for the person
        _install(provider, deps)
        state = provider_state(provider, deps)["state"]
    if state in ("missing_cli", "failed", "installing"):
        raise Refusal(409, f"connect {provider}: it is not ready to connect ({state})")
    if state == "pin_mismatch" or (provider in PIN_REQUIRED and not deps.pin_ready(provider)):      # Setup pins it before the host starts; an absent pin is Setup's to repair
        raise Refusal(409, f"connect {provider}: the build TSaR pinned for it does not hold; run Setup again")
    if state != "ready":
        try:
            deps.start_login(provider)
        except deps.errors as exc:
            raise Refusal(409, f"connect {provider}: {_hint(exc)}") from None
        _LOGINS[provider] = deps.clock()
    def record_intent(data):
        if data["intent"] is not None:
            return False                                      # the first Connect's time stays
        data["intent"] = {"ts": time.time()}
    _edit(seed["create_id"], record_intent)
    ensure_poller(server, deps)
    return {"connected": provider, **status_core(deps)}


def repair_core(server, deps):
    """Re-arm a start that failed (the person's explicit action): the intent stays, the claim clears, the poller claims afresh once the provider reads ready.
    A start the writer accepted but whose flow later failed (activation started, the create record failed) is repaired the same way."""
    seed = _seed(deps)
    if seed["create_id"] is None:
        raise Refusal(409, "the TSaR room is not seeded yet")
    record = _load_record(seed["create_id"])
    flow_failed = record is not None and create_flow.outcome(record) == "failed"
    def rearm(data):
        if data["activation"] != "failed" and not (flow_failed and data["activation"] == "started"):
            raise Refusal(409, f"nothing to repair: the start reads {data['activation']}")
        data.update(activation="none", reason=None)
    _edit(seed["create_id"], rearm)
    ensure_poller(server, deps)
    return {"repaired": True, **status_core(deps)}


def _claim(create_id):
    """none -> claimed in one atomic edit; True only for the caller that made it, and only with an intent recorded."""
    won = []
    def take(data):
        if data["activation"] != "none" or not data["intent"]:
            return False
        data.update(activation="claimed", reason=None)
        won.append(True)
    _edit(create_id, take)
    return bool(won)


def _settle(create_id, activation, reason=None):
    def done(data):
        if data["activation"] != "claimed":
            return False
        data.update(activation=activation, reason=reason)
    _edit(create_id, done)


def _register(deps):
    """A chair's canon is its vendor's user-level `tsar` MCP entry, and nothing else on a fresh machine writes it: write it for the chair's
    provider, and any other selected one that reads ready, before the Create writer seats anyone. The writer adds only an absent entry and
    never overwrites. -> None, or the fixed words the claim fails with; the writer's own words (names, never a value) go to the log."""
    seed = _seed(deps)
    for provider in seed["requested"]:
        if provider != seed["first"] and provider_state(provider, deps)["state"] != "ready":
            continue
        try:
            outcome = deps.register(provider)
        except Exception as exc:
            outcome = f"refused: {type(exc).__name__}"
        if outcome not in ("written", "unchanged"):
            print(f"preview setup: tsar entry for {provider} {outcome[:REASON_CAP]}", flush=True)
            return f"the `tsar` canon entry for {provider} was not registered, so no chair could start; see the switchboard log, then Repair"
    return None


def _run_claimed(server, deps, create_id):
    """Register the canon entry, then run the Create writer for the claimed start: one at a time; the writer's own steps read back before they
    apply and the entry's writer leaves an equal entry alone, so a rerun after a crash is safe."""
    if not _INFLIGHT.acquire(blocking=False):
        return "busy"
    try:
        why = _register(deps)
        if why:
            _settle(create_id, "failed", why)
            return "failed"
        try:
            view = deps.resume(server, create_id)
        except Exception as exc:               # a Refusal from the writer, or anything that stopped it: the claim fails by name, the person repairs
            _settle(create_id, "failed", f"the create writer refused the start ({type(exc).__name__})")
            return "failed"
        if view.get("outcome") == "failed":
            _settle(create_id, "failed", f"the start stopped at step {_failed_step(view) or 'unknown'}")
            return "failed"
        _settle(create_id, "started")
        return "started"
    finally:
        _INFLIGHT.release()


def tick(server, deps):
    """One poll. -> a word when there is nothing left to wait for, else None."""
    seed = _seed(deps)
    create_id = seed["create_id"]
    if create_id is None:
        return None
    snap = _snapshot(create_id)
    if snap["activation"] == "claimed":                       # a claim a crash left half-made
        return _run_claimed(server, deps, create_id)
    if snap["activation"] != "none" or not snap["intent"]:
        return "idle"
    if provider_state(seed["first"], deps)["state"] != "ready":
        return None
    return _run_claimed(server, deps, create_id) if _claim(create_id) else "idle"


def _poll(server, deps, sleep=time.sleep):
    deadline = deps.clock() + WINDOW_S
    while deps.clock() < deadline:
        try:
            if tick(server, deps) is not None:
                return
        except Exception as exc:                              # one bad tick never ends the watch; the window does
            print(f"preview setup: poll error ({type(exc).__name__})", flush=True)
        sleep(POLL_S)


def ensure_poller(server, deps):
    """One owned thread at a time; a second call while it lives does nothing."""
    with _POLL_LOCK:
        if poller_alive():
            return _POLL["thread"]
        thread = _POLL["thread"] = threading.Thread(target=_poll, args=(server, deps), name="preview-activation", daemon=True)
        thread.start()
        return thread


def rearm(server, deps=None):
    """At host start: a recorded intent whose start has not settled gets its poller back. Never raises."""
    try:
        deps = deps or default_deps()
        seed = _seed(deps)
        if seed["create_id"] is not None:
            snap = _snapshot(seed["create_id"])
            if snap["intent"] and snap["activation"] in ("none", "claimed"):
                ensure_poller(server, deps)
    except Exception as exc:
        print(f"preview setup: not re-armed ({type(exc).__name__})", flush=True)


def resume_refusal(create_id, deps=None):
    """The guard create_resume_core asks before it flips start_now: the reason when `create_id` is the preview room and its start has not been
    claimed, else None. An ordinary create (or an install with no seed) is never refused; a seed that will not read is treated as no seed."""
    try:
        deps = deps or default_deps()
        seed = deps.read_seed()
    except Exception:
        return None
    if not _is_preview(seed) or seed.get("create_id") != create_id or _snapshot(create_id)["activation"] != "none":
        return None
    return "the TSaR room starts once its provider connects; use Connect in setup"


def _provider_body(request, route, extra=frozenset()):
    body = _body(request, route, {"provider"} | extra, {"provider"})
    if not isinstance(body["provider"], str) or not all(isinstance(body[key], bool) for key in extra & set(body)):
        raise Refusal(400, f"{route} takes a provider name" + (f" and optional true/false {sorted(extra)}" if extra else ""))
    return body


@machine_route
def setup(request):
    if request.query:
        raise Refusal(400, "/api/preview/setup takes no query")
    return _answer(200, status_core(default_deps()))


@machine_route
def install(request):
    return _answer(200, install_core(_provider_body(request, "/api/preview/setup/install")["provider"], default_deps()))


@machine_route
def connect(request):
    body = _provider_body(request, "/api/preview/setup/connect", frozenset({"auto"}))
    return _answer(200, connect_core(request.server, body["provider"], default_deps(), body.get("auto", False)))


@machine_route
def repair(request):
    _body(request, "/api/preview/setup/repair", set())
    return _answer(200, repair_core(request.server, default_deps()))


def add_routes(register):
    register("GET", "/api/preview/setup", setup, auth="machine")
    register("POST", "/api/preview/setup/install", install, auth="machine")
    register("POST", "/api/preview/setup/connect", connect, auth="machine")
    register("POST", "/api/preview/setup/repair", repair, auth="machine")
