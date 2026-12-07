"""T3 S3b-1 and S3b-2 (design r2 d20d0057 §4-§5, orch 490047): the switchboard long-polls the owner's Telegram bot and spools their texts for the
rooms, and sends for them (POST /api/telegram/send, send_route below).

The poll half of room/telegram.py runs here instead of in a room: the same pairing file (telegram.pairing_path(), read in-process by the
one daemon that owns the token), the same PollLock on <root>\\<botid>\\poll.lock, the same spool and offsets. A room that still polls holds
that lock, so the switchboard then does not poll: the OS lock decides, as it does between rooms today. Each room still drains its own
inbox (Telegram._drain); nothing here records into a room's log.

THE SWITCHBOARD IS NOT A ROOM. telegram.py imports config, and with no ROOM_* environment config.PROJECT, ROOM_HOME and ROOM_TAG resolve to
the tsar room. Nothing here may read them: Poller passes every argument Telegram would default from config, and its room id matches no
registered room, so a text is never treated as "from this room". Up/down changes go to stderr (there is no room log).
Off unless SWITCHBOARD_TELEGRAM=1: switchboard.main imports this module and starts the thread, and ROUTE_MODULES registers the route, only then.
"""
import sys
import threading
import time

from . import registry, switchboard, telegram
from . import telegram_route as route
from .switchboard_rooms import Refusal, _answer, _body

POLLER_ID = "(switchboard)"            # not a valid room id, so it is never a registered room and never counts as a live one


class Poller(telegram.Telegram):
    """telegram.Telegram's pairing, routing and update handling, with no room: its notes go to stderr and a pass only polls."""

    def __init__(self, api=telegram._call, probe=telegram.alive, path=None, shared=None, now=time.monotonic, rooms=None, legacy=None,
                 room_id=POLLER_ID):
        super().__init__(None, None, None, lambda: [], path=path or telegram.pairing_path(), api=api, now=now, room_id=room_id,
                         shared=shared or route.root(), rooms=rooms or (lambda: list(registry.load())), probe=probe,
                         legacy=legacy or telegram.legacy_homes)

    def _note(self, body, **meta):
        sys.stderr.write(f"switchboard: {body}\n")

    def _via(self):
        return False                    # the switchboard IS the Telegram owner, even beside a via-switchboard Steward in room.host

    def pass_(self):
        """One long-poll. -> 1 when updates were fetched and handled, else 0."""
        cfg = self._reload()
        if cfg is None:
            self._release()
            self._status("no Telegram pairing is configured")
            return 0
        return int(self._poll(cfg))


API = telegram._call                   # the Bot API call, read at request time so a test can replace it
POLLER = None                          # the running poll thread's Poller, for queue_route's status (P45-7)
SEND_FIELDS = {"text", "reply", "ref", "account", "buttons"}
REF_MAX = 64


def _pairing():
    try:
        cfg = telegram.read_config(telegram.pairing_path())
    except ValueError as exc:
        raise Refusal(503, f"the Telegram pairing is malformed ({exc})") from None
    if cfg is None:
        raise Refusal(503, "no Telegram pairing is configured, so there is no paired chat")
    return cfg


def send_route(request, caller):
    """POST /api/telegram/send {text, reply, ref | account} (T3 S3b-2, design r2 §5) -> {sent: true}. auth="room": the sending room is the one
    whose credential matched, never a body field. reply:false is `say to=phone`: the room's prefix and the cut at MESSAGE_MAX are the room's own
    (Telegram.send), and the sent message is written to the route ledger under THAT room, so the owner's reply routes back to it. reply:true is the
    "no OC is seated" reply: it carries the account of the spool file it answers, which must be the pairing's account (a mismatch is refused,
    nothing is sent), and it is NOT written to the ledger (it would make that room 'the room that last sent'). The bot token never leaves
    this process: errors come out of telegram._call already scrubbed."""
    if not isinstance(caller, switchboard.Room):
        return _answer(401, {"error": "a room credential is required"})
    try:
        body = _body(request, "/api/telegram/send", SEND_FIELDS, {"text", "reply"})
        text, reply, ref, account = body["text"], body["reply"], body.get("ref"), body.get("account")
        if not isinstance(text, str) or not text.strip():
            raise Refusal(400, "text must be a non-empty string")
        if not isinstance(reply, bool):
            raise Refusal(400, "reply must be true or false")
        if reply and not (isinstance(account, str) and account.strip() and ref is None and len(text) <= telegram.MESSAGE_MAX):
            raise Refusal(400, f"a reply takes the spool file's account, no ref, and text of at most {telegram.MESSAGE_MAX} characters")
        if not reply and not (isinstance(ref, str) and 0 < len(ref) <= REF_MAX and ref.isprintable() and account is None):
            raise Refusal(400, f"a say to the phone takes a ref of at most {REF_MAX} printable characters and no account")
        buttons = body.get("buttons")
        if buttons is not None and not (not reply and isinstance(buttons, list) and 0 < len(buttons) <= 3 and all(
                isinstance(b, list) and len(b) == 2 and isinstance(b[0], str) and 0 < len(b[0]) <= 30 and isinstance(b[1], str)
                and telegram.DELETE_DATA.fullmatch(b[1]) and b[1][2:].startswith(f"{caller.room_id}:") for b in buttons)):
            raise Refusal(400, "buttons are up to three [label, data] pairs of this room's own delete taps, on a say only")
        cfg = _pairing()
        sender = Poller(api=API, room_id=caller.room_id)
        if not reply:
            sender.send(text, ref, buttons)
        elif telegram._account(cfg) != account:
            raise Refusal(409, "that reply belongs to a different Telegram account than the pairing; it was not sent")
        else:
            sender.api(cfg["token"], "sendMessage", {"chat_id": cfg["user_id"], "text": text}, telegram.SEND_TIMEOUT_S)
    except telegram.TelegramError as exc:
        return _answer(502, {"error": str(exc)})
    except Refusal as refusal:
        return _answer(refusal.status, {"error": refusal.message})
    return _answer(200, {"sent": True})


def queue_route(request, caller):
    """GET /api/telegram/queue: the frame's cross-room metadata snapshot, with no pairing read."""
    if not isinstance(caller, switchboard.Machine):
        return _answer(401, {"error": "a machine caller is required"})
    if request.query:
        return _answer(400, {"error": "/api/telegram/queue takes no query fields"})
    try:
        return _answer(200, {**route.queue_snapshot(), "poller": POLLER.status() if POLLER else {"polling": False, "why": "the poller has not started"}})
    except ValueError as exc:
        return _answer(503, {"error": str(exc)})


def add_routes(register):
    register("POST", "/api/telegram/send", send_route, auth="room")
    register("GET", "/api/telegram/queue", queue_route, auth="machine")


def start(stop, poller=None):
    """The poll thread: a pass every telegram.POLL_S until `stop` is set, then the lock is released. A pass that raises is reported once
    per distinct message and the loop goes on."""
    global POLLER
    poller = POLLER = poller or Poller()

    def loop():
        last = None
        try:
            while not stop.is_set():
                try:
                    poller.pass_()
                    last = None
                except Exception as exc:                        # one bad pass must not end polling
                    message = f"{type(exc).__name__}: {telegram.scrub(exc)}"
                    if message != last:
                        sys.stderr.write(f"switchboard: a telegram poll pass failed: {message}\n")
                        last = message
                stop.wait(telegram.POLL_S)
        finally:
            poller._release()
    thread = threading.Thread(target=loop, name="telegram-poll", daemon=True)
    thread.start()
    return thread
