"""oc#201, the phone bridge: the owner texts the Room from Telegram (OC ruling room:159831, REV room:159817).

    t = Telegram(store, log, arc, oc_holders)
    t.pass_()          the telegram thread's poll: one long-poll of getUpdates, records what the owner sent; -> how many it recorded
    t.send(text, ref)  the outbound half, `say to=phone`; raises TelegramError (already scrubbed) when the send fails

CONFIG (oc#289 12a) is the machine's one pairing, %LOCALAPPDATA%\\TSaR\\telegram_secret\\pairing.json = {"token": "...",
"user_id": N}, a product secret no seat reads (resolve.secret_roots), read on every pass, so creating it needs no restart. No
room has a pairing of its own and none depends on another room's folder; `path` is the test seam. A missing file is idle and
quiet. A malformed replacement keeps the last good config and logs once. migrate() copies the old per-room file in once.
INBOUND (oc#274 S2): whichever room's daemon holds the bot's poll lock polls getUpdates; every other room only drains. A
text is accepted only from a PRIVATE chat whose chat.id AND from.id both equal the paired user_id, with text, is routed to
a room (telegram_route.route) and spooled; the offset moves after the spool write or a deliberate rejection. EACH room
drains its own spool (even with no pairing) as a say from jake to its OC holders, exactly a cockpit say's authority: words
only, no approve, grant, Desk or ask-answer route. The one other inbound is a button tap on a delete request or standing rule
(callback_query, same private-chat and user-id test): it is spooled to the room its data names and drained into that room's
room/deletes.py or room/prune_rules.py, never into the OC's mail. Anything else is dropped, logged by sender id only, never its text.
DELIVERY is exactly-once into a room's log: the event and its (telegram:<account>, update id) key commit together
(db.take_inbound), so a crash before the watermark redelivers the file and records nothing. A text for a room whose daemon is down waits in its spool and is delivered late.
OUTBOUND is explicit: nothing is mirrored. A failed send is the caller's to record (mcp._say).
THE TOKEN is in no log line, event or exception text: every error leaves this module through scrub().
"""
import json
import pathlib
import re
import threading
import time
import urllib.request

from . import config, db, jsonstore, local_http, registry, resolve, service
from . import telegram_route as route

POLL_S = 2.0                           # the poller's pause between passes; a pass itself blocks in the long-poll
LONG_POLL_S = 25
REQUEST_TIMEOUT_S = 35                  # over the long-poll, so a dead socket ends a pass
SEND_TIMEOUT_S = 10
BACKOFF_MAX_S = 60
MESSAGE_MAX = 4096                      # Telegram's cap on one message, in characters
PROBE_TIMEOUT_S = 1.0                   # a peer's /api/identity: a daemon that is up answers at once
VIA = "[via telegram] "
START_REPLY = "TSaR is listening. Text me here and it reaches the OC; replies come back only when the OC sends to phone."
TEXT_ONLY = "Text only, please."

DELETE_DATA = re.compile(r"[dr]:([A-Za-z0-9_]{1,40}):[0-9a-f]{12}:[ad]\Z")      # a delete (d) or standing-rule (r) button's callback_data
_TOKEN_IN_TEXT =re.compile(r"\d{5,}:[A-Za-z0-9_-]{20,}")     # a bot token, wherever it turns up (a URL, an error)


class TelegramError(Exception):
    """A Bot API failure. The message has been through scrub(): it is safe to log."""


class TelegramUnconfirmed(TelegramError):
    """The request may have reached the bot: a timeout, a reset or a lost answer on the way to the switchboard. A caller must not say
    "not delivered" for it."""


class TelegramUnpaired(TelegramError):
    """The direct path found no pairing at all: nothing was sent, and nothing could have been."""


def scrub(text, token=None):
    text = str(text)
    if token:
        text = text.replace(token, "<token>")
    return _TOKEN_IN_TEXT.sub("<token>", text)


def _call(token, method, params, timeout):
    """One Bot API call -> its `result`. Every failure is a TelegramError with the token scrubbed out of it."""
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}",
                                 data=json.dumps(params).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except Exception as e:                                   # noqa: BLE001 — scrubbed and re-raised by name
        raise TelegramError(f"{method}: {type(e).__name__}: {scrub(e, token)}") from None
    if not (isinstance(body, dict) and body.get("ok")):
        raise TelegramError(f"{method}: {scrub((body or {}).get('description') if isinstance(body, dict) else body, token)}")
    return body.get("result")


def _via_switchboard(body):
    """POST `body` to the switchboard's /api/telegram/send (ROOM_TELEGRAM_VIA_SWITCHBOARD). Raises TelegramError, or TelegramUnconfirmed."""
    from . import telegram_switchboard          # imported here: telegram_switchboard imports this module
    telegram_switchboard.post(body)


def read_config(path):
    """-> {"token", "user_id"}, or None when the file is absent. Raises ValueError, naming the field, when it is malformed."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise ValueError(f"unreadable ({type(e).__name__})") from None      # never the text: it holds the token
    token, uid = (raw.get("token"), raw.get("user_id")) if isinstance(raw, dict) else (None, None)
    if not isinstance(token, str) or not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
        raise ValueError("token is not a bot token")
    if isinstance(uid, str) and uid.isascii() and uid.isdigit():
        uid = int(uid)                                      # The owner pasted the id as text, in quotes
    if not isinstance(uid, int) or isinstance(uid, bool) or uid <= 0:
        raise ValueError("user_id is not a positive whole number")
    return {"token": token, "user_id": uid}


def pairing_path():
    """The machine's one pairing file (oc#289 12a). The daemon reads it in-process; the fence keeps every seat out."""
    return resolve.pairing_dir() / "pairing.json"


def alive(room_id):
    """True when the daemon registered as `room_id` answers /api/identity as that room (oc#289 12b): identity, not a bare
    open port and not a task's state. Any failure to ask is "not running"."""
    try:
        answer = local_http.identity(service.lookup(room_id)["port"], PROBE_TIMEOUT_S)
        return answer is not None and answer.get("room_id") == room_id
    except (registry.RegistryError, KeyError, ValueError, OSError):
        return False


def legacy_homes():
    """{room id: state folder} of every registered room: where the old per-room telegram.json and offset files were."""
    return {rid: pathlib.Path(row["room_home"]) / "state" for rid, row in registry.load().items()}


def _botid(cfg):
    return cfg["token"].split(":")[0]


def _account(cfg):
    return route.account(_botid(cfg), cfg["user_id"])


def room_prefix(room_id):
    """'[room-id] ' once more than one room is registered, else '': the owner sees which room a text came from."""
    try:
        return f"[{room_id}] " if len(registry.load()) > 1 else ""
    except registry.RegistryError:
        return ""


class Telegram:
    def __init__(self, store, log, arc, oc_holders, path=None, api=_call, now=time.monotonic, room_id=None, shared=None,
                 rooms=None, probe=alive, legacy=legacy_homes):
        """`oc_holders()`: the chairs that hold OC now. `api(token, method, params, timeout)`: the Bot API, a seam for tests.
        `path`: the pairing file (the machine's, unless a test names one). `room_id`: this room, the sender's prefix and the
        inbox it drains. `shared`: the spool (telegram_route.root()). `rooms()`: the registered room ids. `probe(room_id)`:
        whether that peer's daemon is running. `legacy()`: {room id: state folder} of the old per-room files.
        Every room drains its own inbox; whichever holds the bot's poll lock polls it."""
        self.store, self.log, self.arc, self.oc_holders = store, log, arc, oc_holders
        self.path, self.api, self.now = path or pairing_path(), api, now
        self.room_id, self.shared = room_id or config.PROJECT, shared or route.root()
        self.rooms = rooms or (lambda: list(registry.load()))
        self.probe, self.legacy = probe, legacy
        self.pollock = None              # the PollLock this daemon holds, for the one bot its config names
        self.lock = threading.Lock()
        self.cfg = None                  # the last good config
        self.bad = None                  # the malformed-config message already logged, so it logs once
        self.up = None                   # None until the first call, then True/False: only the changes are logged
        self.failures, self.retry_at = 0, 0.0
        self.why, self.why_since = "no poll yet", self.now()    # P45-7: why this daemon is not polling (None = polling), set only by _status
        self.stuck = None                # the last failed-update note, so a refetched poison update is said once
        self.deletes = None              # P45-1: the room's delete requests (room/deletes.py), set by the daemon
        self.rules = None                # P45-2: the room's standing prune rules (room/prune_rules.py), set by the daemon

    def _read(self):
        """The pairing, the one resolver for send and reload: the pairing file, or None when it is absent. A bad one raises
        ValueError (naming the field, never the text), so a malformed pairing never sends from another account."""
        return read_config(self.path)

    # ---- recording ---------------------------------------------------------------------------------------------
    def _note(self, body, **meta):
        return db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc, body=body,
                         meta=dict(meta, bridge="telegram"))

    def _reload(self):
        try:
            cfg = self._read()
        except ValueError as e:
            if str(e) != self.bad:
                self.bad = str(e)
                self._note(f"the Telegram pairing is malformed ({e}); keeping the last good config", event="telegram_config_bad")
            return self.cfg
        self.bad = None
        with self.lock:
            if cfg != self.cfg:                  # a corrected token or pairing starts clean, not behind the old backoff
                self.failures, self.retry_at = 0, 0.0
            self.cfg = cfg
        return cfg

    def migrate(self):
        """oc#289 12a: once, at boot, copy the old per-room telegram.json into the machine's pairing file. Only the daemon
        does this, so the token never passes through a chair, an event or a log line. An existing pairing file (even a
        malformed one) is never replaced. Every registered room's old file is read first: two different pairings (another
        bot, token or user id) are refused and only the ROOMS are named; identical ones write the one. The check, write and
        re-read run under a lock, so two daemons booting together cannot overwrite each other. The sources stay. -> True
        when it wrote the file. With ROOM_TELEGRAM_VIA_SWITCHBOARD the switchboard owns the pairing: a room does nothing here."""
        if self._via():
            return False
        homes = self.legacy()
        with route.locked(self.path.parent / "pairing.lock"):
            if self.path.exists():
                return False
            found, bad = {}, []
            for rid, state in sorted(homes.items()):
                try:
                    cfg = read_config(state / "telegram.json")
                except ValueError:
                    bad.append(rid)
                    continue
                if cfg is not None:
                    found[rid] = cfg
            if bad or len({(c["token"], c["user_id"]) for c in found.values()}) > 1:
                self._note("telegram: no pairing was migrated; the old per-room files " + (
                    f"in {', '.join(bad)} are unreadable" if bad else f"in {', '.join(found)} name different bots or users")
                    + f". Fix them or write {self.path.name} yourself.", event="telegram_migrate_refused")
                return False
            if not found:
                return False
            cfg = next(iter(found.values()))
            jsonstore.write_atomic(self.path, cfg)
            if read_config(self.path) != cfg:
                raise OSError("the migrated pairing did not read back")
            self._note(f"telegram: migrated the pairing for bot {_botid(cfg)} from {', '.join(found)}", event="telegram_migrated")
            return True

    def _transition(self, up, why=None):
        if self.up is not up:
            self.up = up
            self._note("telegram polling is up" if up else f"telegram polling is down: {why}",
                       event="telegram_up" if up else "telegram_down")

    def _status(self, why):
        """P45-7: None while polling, else the one reason this daemon is not. Said once per change, in words and numbers only."""
        if why != self.why:
            self.why, self.why_since = why, self.now()
            if why:
                self._note(f"telegram not polling: {why}", event="telegram_not_polling")

    def status(self):
        """-> {polling, why, for_s, retry_in_s}: bounded, no pairing or token content (queue_route returns it)."""
        t = self.now()
        return {"polling": self.why is None, "why": self.why, "for_s": round(t - self.why_since, 1),
                "retry_in_s": max(0, round(self.retry_at - t, 1))}

    # ---- inbound -----------------------------------------------------------------------------------------------
    def _old_offset(self, botid):
        """The per-room offset file the bridge kept before the shared spool, for seed_offset: the HIGHEST among the registered
        rooms' state folders, so seeding can neither reset the bot nor replay an update already delivered. No room is
        special-cased. None when no room has one."""
        files = [state / f"telegram_offset_{botid}" for _, state in sorted(self.legacy().items())]
        have = [(route.read_int(p, None), p) for p in files if p.exists()]
        have = [(v, p) for v, p in have if v is not None]
        return max(have, key=lambda vp: vp[0])[1] if have else None

    def _reply(self, cfg, text):
        """-> True when the reply went out."""
        try:
            self.api(cfg["token"], "sendMessage", {"chat_id": cfg["user_id"], "text": text}, SEND_TIMEOUT_S)
        except TelegramError as e:
            self._note(f"telegram reply not sent: {e}", event="telegram_reply_failed")
            return False
        return True

    def _handle(self, cfg, update):
        """-> 1 when the update became mail for the OC (or, for a button tap, was spooled to its room), else 0."""
        if isinstance(update.get("callback_query"), dict):
            return self._callback(cfg, update)
        msg = update.get("message")
        if not isinstance(msg, dict):
            return 0
        chat, frm = msg.get("chat") or {}, msg.get("from") or {}
        uid = cfg["user_id"]
        if not (chat.get("type") == "private" and chat.get("id") == uid and frm.get("id") == uid):
            self._note(f"telegram: dropped a message from sender id {frm.get('id')} (chat {chat.get('id')}, "
                       f"{chat.get('type')}); its text is not logged", event="telegram_dropped")
            return 0
        text = msg.get("text")
        if not isinstance(text, str) or not text.strip():
            self._reply(cfg, TEXT_ONLY)
            return 0
        if text.strip() == "/start" or text.startswith("/start "):
            self._reply(cfg, START_REPLY)
            return 0
        rooms = self.rooms()
        reply_to = (msg.get("reply_to_message") or {}).get("message_id")
        acct = _account(cfg)
        builtin = (service.ID,)                                  # the Steward is no registry row: addressed by its reserved id only
        live = {r for r in (*rooms, *builtin) if r == self.room_id or self.probe(r)}      # this daemon is running; each peer answers as itself
        room, body, how = route.route(self.shared, acct, text.strip(), reply_to, rooms, live, builtin)
        if room is None:
            self._reply(cfg, f"Not delivered: {body}.")
            return 0
        route.put(self.shared, acct, room, update["update_id"], {"text": body, "how": how})     # OSError: the offset stays
        if how in ("reply", "prefix") and room not in live:          # addressed to a room that is not running: it waits there
            self._reply(cfg, f"{room} is not running; your text waits for it.")
        elif how in ("last sender", "only room") and len(rooms) > 1:       # one room: nowhere else it could have gone
            self._reply(cfg, f"routed to {room}")
        return 1

    def _callback(self, cfg, update):
        """A delete or standing-rule button (P45). Only the owner's private chat counts; the tap is spooled to the room its data names
        (a registered room or the Steward), like a text, and the phone's spinner is answered. Anything else is dropped, its data never
        logged, and the spinner says so. -> 1 when the tap was spooled (no mail for the OC), else 0."""
        cb = update["callback_query"]
        answer = "Not accepted"
        try:                                                       # P45-7: the spinner is answered whatever goes wrong below
            msg, frm, uid = cb.get("message") or {}, cb.get("from") or {}, cfg["user_id"]
            chat = msg.get("chat") or {}
            match = DELETE_DATA.fullmatch(cb.get("data")) if isinstance(cb.get("data"), str) else None
            ok = bool(match and chat.get("type") == "private" and chat.get("id") == uid and frm.get("id") == uid
                      and match.group(1) in (*self.rooms(), service.ID))
            if ok:
                answer = "Not recorded"                            # until the spool write below has succeeded
                route.put(self.shared, _account(cfg), match.group(1), update["update_id"], {"callback": cb["data"]})
                answer = "Recorded"
            else:
                self._note(f"telegram: dropped a button tap from sender id {frm.get('id')}", event="telegram_dropped")
            return int(ok)
        finally:
            try:
                self.api(cfg["token"], "answerCallbackQuery", {"callback_query_id": cb.get("id"), "text": answer}, SEND_TIMEOUT_S)
            except TelegramError as e:                             # a dead spinner changes nothing, but it is not silent
                self._note(f"telegram: a button tap's spinner was not answered ({scrub(e, cfg['token'])})", event="telegram_answer_failed")

    def _sweep(self):
        """The owner's Desk answers on pending delete requests and rules, and the due standing rules (room/deletes.py, room/prune_rules.py).
        A failing pass is noted, never fatal."""
        for name, steps in (("delete requests", (self.deletes, "sweep")), ("prune rules", (self.rules, "sweep", "tick"))):
            owner, *methods = steps
            for method in methods if owner is not None else ():
                try:
                    getattr(owner, method)()
                except Exception as e:                             # noqa: BLE001 — one bad request must not stop the poll
                    self._note(f"{name}: {method} failed ({type(e).__name__}: {scrub(e)})", event="delete_sweep_failed")

    def pass_(self):
        """One long-poll. A failed call backs off (doubling to BACKOFF_MAX_S) and logs only the up/down changes. With
        ROOM_TELEGRAM_VIA_SWITCHBOARD the switchboard polls: a room only drains its own inbox."""
        self._sweep()
        if self._via():
            return self._drain()
        cfg = self._reload()                # first, so a drain that must tell the owner "no OC" has the pairing to say it on
        n = self._drain()                    # this room's inbox: with no pairing and no lock it still empties
        if cfg is None:
            self._release()
            return n
        return n + self._drain() if self._poll(cfg) else n

    def _poll(self, cfg):
        """The poll half of a pass, for the pairing `cfg`. -> True when updates were fetched and handled, False when this pass did
        not poll (backing off, or another daemon holds the bot's lock). The switchboard's poller (switchboard_telegram) runs only this."""
        botid = _botid(cfg)
        if self.pollock is not None and self.pollock.botid != botid:
            self._release()                  # a config for another bot gives up the old bot's poll
        if self.now() < self.retry_at:
            self._status(f"backing off after {self.failures} failed polls")
            return False
        self.pollock = self.pollock or route.PollLock(self.shared, botid)
        if not self.pollock.try_acquire():
            self._status("the bot's poll lock is held by another process (holder unknown)")
            return False                     # another room's daemon owns getUpdates for this bot
        route.seed_offset(self.shared, botid, self._old_offset(botid))
        try:
            updates = self.api(cfg["token"], "getUpdates", {"offset": route.offset(self.shared, botid),
                                                            "timeout": LONG_POLL_S, "allowed_updates": ["message", "callback_query"]},
                               REQUEST_TIMEOUT_S)
        except TelegramError as e:
            self.failures += 1
            self.retry_at = self.now() + min(BACKOFF_MAX_S, 2 ** self.failures)
            self._transition(False, e)
            self._status(f"backing off after {self.failures} failed polls")
            return False
        self.failures, self.retry_at = 0, 0.0
        self._transition(True)
        for u in updates or ():
            try:
                self._handle(cfg, u)                               # spooled (or deliberately rejected) first ...
                route.save_offset(self.shared, botid, u["update_id"] + 1)      # ... then the offset moves
            except Exception as e:                                 # noqa: BLE001 — P45-7: any failure holds the offset, so no later update skips this one
                kind = "spool failed" if isinstance(e, OSError) else f"handling failed ({type(e).__name__})"
                said = f"telegram {kind}: {scrub(e, cfg['token'])}; the offset stays"
                if said != self.stuck:                             # the same update is refetched every pass: say it once
                    self.stuck = said
                    self._note(said, event="telegram_spool_failed" if isinstance(e, OSError) else "telegram_handle_failed")
                self._status(f"stuck on one update: {kind}")
                return True
        self.stuck = None
        self._status(None)
        return True

    def _release(self):
        if self.pollock is not None:
            self.pollock.release()
            self.pollock = None

    def _drain(self):
        """Every inbound spooled for this room, oldest first: recorded as a say from the owner to the OC holders, then the
        watermark moves and the file goes. A crash between the two redelivers the file; take_inbound finds its key and records
        nothing: exactly-once into the log."""
        n = 0
        for acct, uid, path, env in route.pending(self.shared, self.room_id):
            try:
                if isinstance(env, dict) and "callback" in env:
                    owner = self.rules if str(env["callback"]).startswith("r:") else self.deletes
                    try:
                        if owner is not None:
                            owner.tap(env["callback"])
                    except Exception as e:                         # noqa: BLE001 — a failing tap must never hold the spool (F1)
                        self._note(f"telegram: a button tap failed ({type(e).__name__}: {scrub(e)}); it is dropped",
                                   event="telegram_tap_failed")
                elif env is not None:
                    text = env.get("text") if isinstance(env, dict) else None
                    to = list(self.oc_holders())
                    if not isinstance(text, str):
                        self._note(f"telegram: spool file {uid} came without text and was dropped", event="telegram_spool_bad")
                    elif to:
                        # keyed by the update id, so a crash before the watermark below redelivers the file and records nothing
                        if db.take_inbound(self.log, self.store, f"telegram:{acct}", str(uid), frm="jake", to=to, kind="say",
                                           arc=self.arc, body=VIA + scrub(text), meta={"via": "telegram", "routed_by": env.get("how")}):
                            n += 1
                    elif (sent := self._reply_to(acct, f"No OC is seated in {self.room_id}, so that was not delivered.")) is not True:
                        said = "the reply is unconfirmed (it may have gone); the owner's text retained" if sent is None else \
                            "no reply could be sent; the owner's text, not delivered"
                        self._note(f"telegram: no OC is seated in {self.room_id} and {said}: {scrub(text)}", event="telegram_undelivered")
                route.done(self.shared, acct, self.room_id, uid, path)
            except OSError as e:
                self._note(f"telegram spool drain failed: {scrub(e)}", event="telegram_spool_failed")
                break
        return n

    def _reply_to(self, acct, text):
        """A reply on the pairing this spool file belongs to, when this room still has it; never to another account. Via the switchboard
        (which compares the account) -> True, False (not sent) or None (unconfirmed: it may have gone)."""
        if self._via():
            try:
                _via_switchboard({"text": text, "reply": True, "account": acct})
            except TelegramUnconfirmed as e:
                self._note(f"telegram reply unconfirmed: {e}", event="telegram_reply_unconfirmed")
                return None
            except TelegramError as e:
                self._note(f"telegram reply not sent: {e}", event="telegram_reply_failed")
                return False
            return True
        cfg = self.cfg
        return cfg is not None and _account(cfg) == acct and self._reply(cfg, text)

    def _via(self):
        """Whether this room leaves Telegram to the switchboard (ROOM_TELEGRAM_VIA_SWITCHBOARD). Read per call; the switchboard's own
        Poller answers False, since in room.host it shares this process's config with the Steward room, which has it on."""
        return config.TELEGRAM_VIA_SWITCHBOARD

    # ---- outbound ----------------------------------------------------------------------------------------------
    def send(self, text, ref, buttons=None):
        """`say to=phone`: the paired chat gets `text`, cut at MESSAGE_MAX with a pointer to room event `ref`. Via the switchboard, the
        switchboard adds the prefix, cuts, sends and ledgers; a room reads no pairing and holds no token."""
        if self._via():
            return _via_switchboard({"text": text, "reply": False, "ref": ref, **({"buttons": buttons} if buttons else {})})
        try:
            cfg = self._read()                   # the file itself: a config made mid-long-poll is not waited for
        except ValueError as e:
            with self.lock:
                cfg = self.cfg                   # malformed: the last good one, as the poll does
            if cfg is None:
                raise TelegramError(f"the Telegram pairing is malformed ({scrub(e)}) and there is no earlier good config") from e
        if cfg is None:
            raise TelegramUnpaired("no Telegram pairing is configured, so there is no paired chat")
        text = room_prefix(self.room_id) + text
        if len(text) > MESSAGE_MAX:
            tail = f"… [cut; full text at {ref}]"
            text = text[:MESSAGE_MAX - len(tail)] + tail
        params = {"chat_id": cfg["user_id"], "text": text}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in buttons]]}
        sent = self.api(cfg["token"], "sendMessage", params, SEND_TIMEOUT_S)
        if isinstance(sent, dict) and isinstance(sent.get("message_id"), int):
            try:                                 # replies to this message, and 'the room that last sent', route by it
                route.record_sent(self.shared, _account(cfg), sent["message_id"], self.room_id)
            except OSError as e:
                self._note(f"telegram route ledger not written: {scrub(e, cfg['token'])}", event="telegram_ledger_failed")
