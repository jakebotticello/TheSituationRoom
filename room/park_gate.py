"""P55-9 S2: the room's own answer to "can I be parked right now?", served as the `park` block of the Steward's `state` export.

    block(srv, room, arc, chairs) -> {"v": 1, "checked": [item...], "busy": ["item: why"...], "unknown": ["item: why"...]}

Parking stops every seat and the room's process, so anything that is mid-work loses it. Each item below is read from the room's own
accessor, COMPLETE and strict (an unreadable or malformed store is unknown, never an empty one), and any item that cannot be read is
`unknown`, which the switchboard treats exactly like busy: it refuses the park by name. A seat is checked before the drain vacates it:
  seats      every configured chair: no spawn or resume in flight; an occupied one reads `idle` or `gone` (the drain must still prove a
             gone one stopped) AND has no approval held or allowed-but-not-yet-run (approve.outstanding). Both are asked of each.
  seams      no seam test run on the ledger is `open` or `no_receipt` (a run can outlive its chair's turn and its daemon)
  handoffs   no handoff request in any state but a terminal one (the whole request store, not the export's newest 20)
  fable      no Fable decision without an outcome and nothing queued for its worker
  runner     no submitted runner request without a logged result or no_result
  guests     no guest in use now (Guests.park_hold: a recent call, mid-turn, or an unread wake); being registered alone does not hold
  phone      no phone door is listening (the live socket, not the saved port: that one only applies at the next start)
The mode is not here: the export already carries it, and the switchboard requires `dormant`. Races stay: a turn that starts after this
read is stopped like any Stop (force). Nothing here changes state."""
from . import parked, requests as requests_mod, roomconfig

VERSION = 1
ITEMS = parked.GATE_ITEMS             # one list, owned by the reader of the block (parked.gate_refusal)


def _need(value, what):
    if value is None:
        raise LookupError(f"no {what} on this daemon")
    return value


def _seats(srv, room, arc, chairs):
    occ, approvals = _need(getattr(room, "occupancy", None), "occupancy"), _need(getattr(srv, "approvals", None), "approvals service")
    busy = []
    for chair in sorted(chairs):
        if occ.launching(chair):
            busy.append(f"{chair} is being started")
        if occ.ref(chair) is None:
            continue
        state = occ.state(chair)
        if state is None:
            raise LookupError(f"{chair} is seated but its state cannot be read")
        if state not in ("idle", "gone"):          # a gone seat's process is down: Park's drain stops it and must prove that
            busy.append(f"{chair} is {state}")
        held = approvals.outstanding(chair)
        if held:
            busy.append(f"{chair} has {held} approval(s) held or not yet run")
    return busy


def _seams(srv, room, arc, chairs):
    rows = _need(getattr(srv, "approvals", None), "approvals service").seams.open_rows()
    return [f"seam run {r['nonce'][:8]} on {r['wt']} is {r['state']}" for r in rows]


def _handoffs(srv, room, arc, chairs):
    reqs = _need(getattr(srv, "requests", None), "request store").snapshot(strict=True)
    return [f"handoff request {r.get('id')} is {r.get('state')}" for r in reqs if r.get("state") not in requests_mod.TERMINAL]


def _fable(srv, room, arc, chairs):
    fable = _need(getattr(room, "fable", None), "Fable service")
    busy = [f"Fable decision {e['id']} has no outcome" for e in fable.open_decisions()]
    if fable.work.qsize():
        busy.append(f"{fable.work.qsize()} Fable item(s) queued")
    return busy


def _runner(srv, room, arc, chairs):
    owed = _need(getattr(room, "runner_poll", None), "runner poll").owed()
    return [f"runner request {nonce[:8]} has no result yet" for nonce in owed]


def _guests(srv, room, arc, chairs):
    guests = _need(getattr(srv, "guests", None), "guest registry")
    names = guests.names(strict=True)           # an unreadable registry raises, so it reads unknown, never as no guests
    return [f"guest {name} {why}" for name in sorted(names) if (why := guests.park_hold(name))]


def _phone(srv, room, arc, chairs):
    door = getattr(srv, "remote", None)
    return [] if door is None else [f"the phone door is on (port {door.port})"]


CHECKS = {"seats": _seats, "seams": _seams, "handoffs": _handoffs, "fable": _fable, "runner": _runner, "guests": _guests, "phone": _phone}


def block(srv, room, arc, chairs):
    """The park block. `chairs`: every configured chair of this room's arc, vacant or not. Never raises: a check that does is `unknown`."""
    busy, unknown = [], []
    for item in ITEMS:
        try:
            busy += [f"{item}: {why}" for why in CHECKS[item](srv, room, arc, chairs)]
        except Exception as exc:                  # noqa: BLE001 - named as unknown, which refuses the park; never a pass
            unknown.append(f"{item}: {type(exc).__name__}: {str(exc)[:120]}")
    return {"v": VERSION, "checked": list(ITEMS), "busy": busy, "unknown": unknown}


def configured_chairs(arc):
    """Every chair this room's config seats on `arc` (or on no arc), occupied or not."""
    cfg = roomconfig.current()
    return [name for name in cfg.chairs if cfg.arc_of(name) in (None, arc)]
