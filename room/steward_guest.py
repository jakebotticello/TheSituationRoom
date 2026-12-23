"""P46-8 route A: the Steward asks this room to add or invite one guest, so Create Room's guest step has no hand step.

    out = steward_guest.add(guests, once, record, receipt_id, name)    mint one guest; once per receipt
    out = steward_guest.invite(guests, name)                           a read: the join prompt of a live guest
    out = steward_guest.connector(guests, name)                        a read: the connector entry of a live guest, for a re-paste (P23-270)

Target side only. The route that authenticates the Steward (steward_link.require) and binds `once`/`record` to the room log is wired in
server.py: POST /api/steward/guest {op: add | invite | connector, name}. There is no revoke. The answer is safe metadata and the join prompt, never a
token or a token path.

One receipt id is one add. once() records the intent before the guest is minted and the outcome after, so a repeat returns the recorded
result and a repeat with no outcome yet is a 409 pending: nothing ever mints twice. This module does not reconcile a pending add; it
only refuses it. What it gives the CALLER to reconcile with is the guest_added event's by = steward:<receipt id>, served by read kind
guests: a row this receipt made is the flow's own, and any other row is a guest that already existed, never this flow's success.
add() refuses an existing name by name (a name is never reused).
One window is not covered, a named residual: a crash, or a db.record failure that is not an OSError, after the registry row and before its
guest_added event leaves a live guest with no added_by, which reads as a guest that already existed, and the receipt stays pending.
"""
from . import config, guests as guests_mod, steward_link
from .seatreg import SeatError
from .steward_seat import _admit, _check_receipt, _record

ACTION = "guest_add"
ADDED, REFUSED = "added", "refused"
OUTCOMES = (ADDED, REFUSED)
OPS = ("add", "invite", "connector")
BY = "steward:"                     # guest_added's `by` is BY + the receipt id: the proof an add was this receipt's


def _prompt(guests, name):
    """-> {"prompt"} for a live guest, or {"prompt": None, "prompt_error"}: the room cannot name a /boot project, the registry will not read,
    or (on a repeat) the guest has since been revoked. `added` is the receipt's historical outcome; prompt_error says why there is no prompt."""
    try:
        return {"prompt": guests.invite(name)["prompt"]}
    except guests_mod.GuestError as e:
        return {"prompt": None, "prompt_error": str(e)[:200]}


def add(guests, once, record, receipt_id, name):
    """-> {outcome: added, name, fingerprint, prompt, receipt[, repeat][, prompt_error][, receipt_error]}. Raises SeatError: 400 for a bad
    receipt id or name, 409 for a pending or changed receipt, a recorded refusal, or a name the room refuses (recorded on the receipt; the
    409 says so when that write failed)."""
    _check_receipt(receipt_id)
    if not isinstance(name, str) or not guests_mod.NAME_RE.fullmatch(name):
        raise SeatError(400, "name is 2-16 lowercase letters and digits, starting with a letter")
    if (repeat := _admit(once, receipt_id, ACTION, config.PROJECT, {"name": name}, OUTCOMES)) is not None:
        return {**repeat, **_prompt(guests, name)} if repeat.get("outcome") == ADDED else repeat
    try:
        made = guests.add(name, by=BY + receipt_id)
    except (guests_mod.GuestError, OSError) as e:        # nothing minted that a later receipt cannot replace: no row, or a token file it overwrites
        # only the room's own named refusal (guests.add's "guest not added: <why>") is echoed. Any other text, an OSError's or a registry read
        # failure's GuestError, can carry a state path (the token file, the registry), so it is never echoed or recorded
        named = isinstance(e, guests_mod.GuestError) and str(e).startswith("guest not added: ")
        reason = str(e)[:150] if named else "guest not added: the token file or registry could not be written or read"
        failed = _record(record, receipt_id, "refused", steward_link.detail(outcome=REFUSED, reason=reason))
        raise SeatError(409, reason + (" (the refusal was not recorded on the receipt, which stays pending)" if failed else "")) from None
    out = {"outcome": ADDED, "name": name, "fingerprint": made["fingerprint"]}
    error = _record(record, receipt_id, "ok", steward_link.detail(**out))
    return {**out, **_prompt(guests, name), "receipt": receipt_id, **({"receipt_error": error} if error else {})}


def invite(guests, name):
    """-> {outcome: invited, name, prompt}. A read: nothing is minted, stored or logged. Raises SeatError 400 for a bad name, 409 when the
    guest is not live or the room cannot name a /boot project."""
    if not isinstance(name, str) or not guests_mod.NAME_RE.fullmatch(name):
        raise SeatError(400, "name is 2-16 lowercase letters and digits, starting with a letter")
    try:
        return {"outcome": "invited", "name": name, "prompt": guests.invite(name)["prompt"]}
    except guests_mod.GuestError as e:
        raise SeatError(409, str(e)[:200]) from None


def connector(guests, name):
    """-> {outcome: connector, name, room, connector}. A read: nothing is minted, rotated, stored or logged, and the entry holds no token.
    `room` is this room's id, so a re-paste list keys on room id + guest name. Raises SeatError 400 for a bad name, 409 when the guest is not
    live or the entry cannot be built (an installed room with no published launcher)."""
    if not isinstance(name, str) or not guests_mod.NAME_RE.fullmatch(name):
        raise SeatError(400, "name is 2-16 lowercase letters and digits, starting with a letter")
    try:
        got = guests.connector_entry(name)
    except guests_mod.GuestError as e:
        raise SeatError(409, str(e)[:300]) from None
    return {"outcome": "connector", "name": name, "room": config.PROJECT, "connector": got["connector"]}
