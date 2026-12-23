"""orch#138 case 2: a room's current OC starts a stopped Steward host (the TSaRSwitchboard task: 8780, composing the Steward room on 8781).

    start(version=None, ctl=None) -> {"outcome": "already up" | "started", "version", "boot_id", "components"}, or raises StartError

The room is the one thing still running when the host is down, so its daemon starts the host the way room.install does
(switchboard_ctl): the INSTALLED task script of the version it is executing, `-Action start`, fixed argv, the install root as AppRoot.
No caller value reaches the command line. A checkout refuses (no INSTALLED_REF): only an install has the stable launcher and an AppRoot.
"started" is claimed only when the host's health and the Steward room's own /api/identity agree on one boot of a Steward that is up;
anything less is an error naming what was seen, never a success. A host already answering on 8780 is reported and nothing is run when its Steward is proved up the same way; otherwise
it is an error naming what was seen.
"""
import pathlib
import threading
import time

from . import coderef, service, steward, switchboard_ctl, switchboard_port
from .switchboard_ctl import SCRIPT, SwitchboardError

MARKER = "INSTALLED_REF"
STEWARD_WAIT_S, PACE_S = 30.0, 0.5       # the script returns once the switchboard answers; the Steward room boots after it
LOCK = threading.Lock()


class StartError(RuntimeError):
    pass


def _report(up):
    return {"version": up.get("version"), "boot_id": up.get("boot_id"), "components": switchboard_ctl._components(up)}


def _up_steward(ctl, up):
    """-> why the Steward room is not yet proved up on this host's boot, or None when health and its own identity agree."""
    comp = (up.get("components") or {}).get("steward")
    if not isinstance(comp, dict):
        return "the host reports no Steward component"
    if comp.get("state") != "up" or not comp.get("boot_id"):
        return f"the Steward component is {comp.get('state')}" + (f" ({comp['reason']})" if comp.get("reason") else "")
    if comp.get("port") != service.PORT:                  # the product's one Steward port, never a port the host names
        return f"the Steward component names port {comp.get('port')}, not {service.PORT}"
    try:
        ident = ctl.probe(service.PORT)
    except (OSError, ValueError) as exc:
        return f"port {service.PORT} did not answer /api/identity ({type(exc).__name__})"
    if not ident or ident.get("room_id") != steward.ROOM_ID or ident.get("boot_id") != comp["boot_id"]:
        return f"port {service.PORT} does not answer as the Steward room on boot {comp['boot_id']}"
    return None


def _not_proved(ctl, up):
    """-> why an answering host is not proved up (no boot id, or the Steward is not proved on that boot), or None."""
    return _up_steward(ctl, up) if up.get("boot_id") else "the host reports no boot id"


def start(version=None, ctl=None, clock=time.monotonic, sleep=time.sleep):
    version = pathlib.Path(version or coderef.ROOT)
    try:
        sha = (version / MARKER).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        raise StartError("this room runs from a checkout, not an install; the installed room starts the Steward") from None
    ctl = ctl or switchboard_ctl.Controller(version.parent, clock=clock, sleep=sleep)
    if not LOCK.acquire(blocking=False):
        raise StartError("another start is already running in this daemon; check the Steward's health instead of starting again")
    try:
        up = ctl.health()
        if up is not None:
            why = _not_proved(ctl, up)
            if why is not None:
                raise StartError(f"the host answers on {switchboard_port.PORT} but the Steward is not proved up: {why}; nothing was started")
            return {"outcome": "already up", **_report(up)}
        ctl.preflight(version, sha, start_host=True)         # the target has the stable launcher and the task script
        ctl.runner(version / "room" / SCRIPT, "start", ctl.root)
        deadline, why = clock() + STEWARD_WAIT_S, "the host did not answer"
        while True:
            try:
                up = ctl.health()
            except SwitchboardError:        # the script already ran: a slow or odd read is not "untouched", so it waits out the deadline
                up, why = None, "a health read failed after the start ran"
            if up is not None:
                why = _not_proved(ctl, up)
                if why is None:
                    return {"outcome": "started", **_report(up)}
            if clock() >= deadline:
                raise StartError(f"the start ran but the Steward is not proved up after {STEWARD_WAIT_S:g} s: {why}; not claiming started")
            sleep(PACE_S)
    except SwitchboardError as exc:
        raise StartError(str(exc)) from None
    finally:
        LOCK.release()
