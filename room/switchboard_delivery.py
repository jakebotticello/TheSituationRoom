"""T3 S2c2 (contract §3, design r2 d20d0057): the switchboard delivers each spooled letter to the room it is for.

A pass walks <spool>\\<dest_room>\\*.json (switchboard_letters.spool_root). For each envelope it checks the registered port answers AS the
destination room (the delivery token is never sent to anything else), then POSTs the envelope to that room's /api/letters/deliver
with the destination's delivery token (switchboard_creds.Store.deliver). Only a 200 whose answer echoes the delivery_id with
stored: true counts: the receipt is written (switchboard_letters.mark_delivered) and THEN the envelope goes; a receipt that cannot be
written leaves the envelope for the next pass (the room dedups a repeat). Any other outcome leaves the envelope, writes
<envelope>.try with the attempt count, the last error, the time of the first failure and the next time to try (doubling back-off,
capped at 5 minutes). A failed attempt made WINDOW_S or more after the first failure marks the letter failed: kept, named in that
file and on stderr, and not retried until someone removes the .try file. The window is a retry horizon, not a delivery deadline: a
due attempt after it still delivers if the room answers; only a failure then is terminal.
P55-9: a delivery runs whole under its destination's lock (switchboard_letters.dest_lock): the retry-state read, the back-off decision,
the probe, the POST, the receipt and every `.try` write, so a park's reset can never be undone by a delivery that began before it. The
destination is the spool folder the envelope sits in; an envelope that names another room fails by name. A destination whose port refuses,
or gives no answer in time, and holds a VALID park marker (room/parked.py, carried on the probe row) is paused: no probe-failure count, no
`.try` write. So a marked room that hangs is held too, not counted. A room that answers is up whatever its marker says, any other error
keeps today's failure (another room on the port, no readable identity), and an invalid marker is named in the failure and changes
nothing else; a pause also removes that envelope's own retry record, so an old first_at never ages through it. A lock that stays busy
(letters.DestBusy) leaves the letter, and the rest of that room's letters, for the next pass and says so on stderr: it is not a failure and
writes no retry state. A spool folder that is not a room id is skipped by name.
Runs only when SWITCHBOARD_LETTERS=1 (switchboard.main starts the thread). Nothing here logs a token.
"""
import json
import sys
import threading
import time

from . import attest, registry, service, switchboard, switchboard_creds
from . import switchboard_letters as letters

POST_TIMEOUT_S = 5
PASS_EVERY_S = 5
BACKOFF_S, BACKOFF_CAP_S, WINDOW_S = 2, 300, 3600
LETTER_KEYS = ("delivery_id", "source_room", "from", "dest_room", "to", "body", "created")


class NotProven(OSError):
    """The port did not prove it holds the delivery token: the bearer was never written."""


class MaybeDelivered(OSError):
    """The request had begun to leave when the connection failed: the room may have stored the letter (it dedups a repeat)."""


def post(port, token, letter):
    """-> (status, body bytes) from the room's deliver route, sent only after that port proved it holds the delivery token (attest.py,
    schema C) on the same socket. A refused proof or a connection failure raises OSError; a failure once the request had begun to leave
    says so ("may have been delivered"): the letter stays spooled and the room dedups a repeat."""
    try:
        return attest.request(
            port, token=token, direction=attest.LETTER_DELIVERY, sender="switchboard", recipient=letter["dest_room"],
            prove_path="/api/letters/prove", method="POST", path="/api/letters/deliver", body=json.dumps(letter).encode("utf-8"),
            timeout=POST_TIMEOUT_S, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    except attest.ProofRefused:
        raise NotProven(f"port {port} did not prove it is {letter['dest_room']}; nothing was sent") from None
    except attest.NotSent as exc:
        raise OSError(f"{type(exc.cause).__name__}") from None
    except attest.MaybeSent as exc:
        raise MaybeDelivered(f"{type(exc.cause).__name__}") from None


def _state(envelope):
    return letters.tries(envelope)


def _fail(envelope, error, now):
    """Record one failed attempt against the envelope. Unrecordable is reported on stderr, never raised: the pass goes on."""
    state = _state(envelope)
    attempts = int(state.get("attempts", 0)) + 1
    first_at = state.get("first_at")
    if not isinstance(first_at, (int, float)) or isinstance(first_at, bool):
        first_at = now                      # the first failure, or a record from before the window: its window starts now
    failed = now - first_at >= WINDOW_S
    state = {"attempts": attempts, "last_error": error, "failed": failed, "first_at": first_at,
             "next_at": now + min(BACKOFF_S * 2 ** (attempts - 1), BACKOFF_CAP_S)}
    try:
        envelope.with_suffix(".try").write_text(json.dumps(state), encoding="utf-8")
    except OSError as exc:
        sys.stderr.write(f"switchboard: the retry record for {envelope.name} was not written: {type(exc).__name__}\n")
    if failed:
        sys.stderr.write(f"switchboard: letter {envelope.name} FAILED after {attempts} attempts over {int((now - first_at) // 60)} min and is kept: {error}\n")
    return state


def _forget_tries(envelope):
    """Drop this envelope's own retry record (lock held). An unlink that fails is reported and the pause goes on: Wake's reset names it."""
    try:
        envelope.with_suffix(".try").unlink(missing_ok=True)
    except OSError as exc:
        sys.stderr.write(f"switchboard: the retry record for {envelope.name} was not removed: {type(exc).__name__}\n")


def _detail(body):
    try:
        document = json.loads(body)
    except ValueError:
        return ""
    text = (document.get("detail") or document.get("error") or "") if isinstance(document, dict) else ""
    return str(text).strip().split("\n")[0][:200]


def deliver_one(envelope, store, probe, send, clock):
    """-> True when this pass delivered the letter and wrote its receipt. `clock` is the time source, read once the destination's lock is
    held (never before), so nothing here, the retry record included, is a snapshot older than the lock. A lock that stays busy raises
    letters.DestBusy, untouched: the caller (run_pass) skips that destination for the rest of the pass, so one busy room costs one wait."""
    folder = envelope.parent.name
    with letters.dest_lock(folder):
        return _deliver_locked(envelope, folder, store, probe, send, clock())


def _deliver_locked(envelope, folder, store, probe, send, now):
    state = _state(envelope)
    if state.get("failed") or now < state.get("next_at", 0):
        return False
    try:
        letter = json.loads(envelope.read_text(encoding="utf-8"))
        if not isinstance(letter, dict) or not all(key in letter for key in LETTER_KEYS):
            raise ValueError
    except (OSError, ValueError):
        _fail(envelope, "the spooled envelope is unreadable or incomplete", now)
        return False
    dest = letter["dest_room"]
    if dest != folder:
        _fail(envelope, f"the envelope names room {dest} but sits in room {folder}'s spool folder", now)
        return False
    try:
        entry = registry.load().get(dest) or (service.lookup(dest) if dest == service.ID else None)     # the builtin Steward has no row
    except registry.RegistryError as exc:
        _fail(envelope, f"the room registry will not read: {exc}", now)
        return False
    if entry is None:
        _fail(envelope, f"room {dest} is no longer registered", now)
        return False
    row = probe(entry)
    if row["error"] or not row["up"]:
        if row.get("parked"):                          # room_row carries a valid marker only for a port that refused or gave no answer
            _forget_tries(envelope)                    # parked on purpose: no failure counted, and no old first_at ages through the pause
            return False
        why = row["error"] or f"room {dest} is not running"
        if bad := row.get("park_marker_error"):
            why += f"; its park marker is not used: {bad}"
        _fail(envelope, why, now)
        return False
    token = store.deliver(dest)
    if token is None:
        _fail(envelope, f"no delivery credential is issued for room {dest}", now)
        return False
    try:
        status, body = send(entry["port"], token, {key: letter[key] for key in LETTER_KEYS})
    except (OSError, ValueError) as exc:
        _fail(envelope, f"the room did not take the letter: {type(exc).__name__}", now)
        return False
    try:
        answer = json.loads(body) if status == 200 else None
    except ValueError:
        answer = None
    if status != 200 or not (isinstance(answer, dict) and answer.get("delivery_id") == letter["delivery_id"] and answer.get("stored") is True):
        _fail(envelope, f"HTTP {status}" + (f": {_detail(body)}" if _detail(body) else "; storage was not confirmed"), now)
        return False
    try:
        letters.mark_delivered(envelope, letter)
    except OSError as exc:
        _fail(envelope, f"delivered, but the receipt was not written ({type(exc).__name__}); the letter is kept", now)
        return False
    return True


def run_pass(store=None, probe=switchboard.room_row, send=post, now=time.time):
    """One walk of the spool. -> the number of letters delivered."""
    store = store or switchboard_creds.Store()
    delivered = 0
    try:
        folders = sorted(path for path in letters.spool_root().iterdir() if path.is_dir())
    except OSError:
        return 0
    for folder in folders:
        for envelope in sorted(folder.glob("*.json")):
            try:
                delivered += deliver_one(envelope, store, probe, send, now)
            except letters.DestBusy as exc:        # one wait per room per pass: the rest of its letters wait for the next pass
                sys.stderr.write(f"switchboard: room {folder.name}'s letters are left for the next pass: {exc}\n")
                break
            except ValueError as exc:              # a folder that is not a room id: named, skipped, never a pass that stops short of the rest
                sys.stderr.write(f"switchboard: spool folder {folder.name!r} is skipped: {exc}\n")
                break
    return delivered


def start(stop):
    """The delivery thread: a pass every PASS_EVERY_S until `stop` is set. A pass that raises is reported and the loop goes on."""
    def loop():
        while not stop.wait(PASS_EVERY_S):
            try:
                run_pass()
            except Exception as exc:                        # one bad pass must not end delivery
                sys.stderr.write(f"switchboard: a delivery pass failed: {type(exc).__name__}\n")
    thread = threading.Thread(target=loop, name="letter-delivery", daemon=True)
    thread.start()
    return thread
