"""Dedicated callback-only approval bot; no room Telegram ownership or text grants."""
import http.client
import json
import re
import time
import urllib.error
import urllib.request

from .grants import ADD_REFUSALS, ASK_S
from .policy import Refused


CALLBACK = re.compile(r"(approve|deny|rerequest|extend):([0-9a-f]{32})\Z")
UNREADABLE = "Push result (unreadable)"
LIMIT = 4000
# The Bot API server's own text for an edit that would change nothing (tdlib/telegram-bot-api Client.cpp, MESSAGE_NOT_MODIFIED).
NOT_MODIFIED = ("Bad Request: message is not modified: specified new message content and reply markup are exactly the same "
                "as a current content and reply markup of the message")


def _when(utc):
    return time.strftime("%a %H:%M %Z", time.localtime(utc))


def summary(body):
    """The phone line for one outbox body: status and identity first, then the reason. Never the raw JSON, and never a throw: anything
    that is not a result object with a string room_id is the fixed unreadable line, so one bad row cannot block the rows behind it.
    A missing or non-string status reads "unknown", never as a success."""
    try:
        result = json.loads(body)
    except (TypeError, ValueError):
        return UNREADABLE
    if not isinstance(result, dict) or not isinstance(result.get("room_id"), str):
        return UNREADABLE
    status, destination, oid, reason, ref = (result.get(k) for k in ("status", "destination", "commit_oid", "reason", "ref"))
    if status == "approval_refused":
        status = "approval refused"
    branch = f" [{ref.removeprefix('refs/heads/')}]" if isinstance(ref, str) and ref.startswith("refs/heads/") and ref != "refs/heads/main" else ""
    text = (f"Push {status if isinstance(status, str) and status else 'unknown'}: "
            f"{destination if isinstance(destination, str) and destination else 'no destination'}{branch} "
            f"{oid[:12] if isinstance(oid, str) and oid else 'no commit'} (room {result['room_id']})")
    return (text + " — " + reason if isinstance(reason, str) and reason else text)[:LIMIT]


def _unchanged(error):
    """Whether an HTTP error is exactly Telegram's own "nothing to change" answer: status 400 and its parsed error object."""
    if error.code != 400:
        return False
    try:
        value = json.load(error)
    except (OSError, ValueError, http.client.HTTPException):
        return False
    return (isinstance(value, dict) and value.get("ok") is False and value.get("error_code") == 400
            and value.get("description") == NOT_MODIFIED)


def api(token, method, params):
    req = urllib.request.Request("https://api.telegram.org/bot" + token + "/" + method,
                                 data=json.dumps(params).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=35) as response:
            value = json.load(response)
        if not isinstance(value, dict) or not value.get("ok"):
            raise ValueError()
        return value["result"]
    except (OSError, ValueError, KeyError, http.client.HTTPException) as error:
        if method == "editMessageText" and isinstance(error, urllib.error.HTTPError) and _unchanged(error):
            return True         # the message already shows exactly this edit, so it is delivered
        # API exception strings contain the token-bearing URL.
        raise Refused("approval Telegram API unavailable") from None


class Bot:
    def __init__(self, store, token, user_id, api=api):
        """store is the Grants object: it holds asks and takes the owner's tap."""
        if type(user_id) is not int or user_id <= 0:
            raise Refused("fixed Telegram user id required")
        self.store, self.token, self.user_id, self.api = store, token, user_id, api
        self.offset = 0
        self.edit_error = None

    def prompt(self, ask):
        """One ask, shown once. The first commit is display data; the tap authorizes the frozen scope."""
        if ask.get("message_id") is not None:
            return
        scope = ask["scope"]
        branches = ", ".join(["main", *(branch.removeprefix("refs/heads/") for branch in scope.refs)])
        text = (f"Push access request\nRoom: {scope.room_id}\nRepo: {scope.destination} (fast-forward only)\nBranches: {branches}\n"
                f"Workspace: {scope.workspace}\nFirst commit: {ask['first_oid'][:12]}\n"
                f"Approve 24 hours for this repo? Tap within {ASK_S // 60} minutes. No automatic renewal.")
        request = ask["request_id"]
        sent = self.api(self.token, "sendMessage", {"chat_id": self.user_id, "text": text,
            "reply_markup": {"inline_keyboard": [[{"text": "Approve 24 hours", "callback_data": "approve:" + request},
                                                     {"text": "Deny", "callback_data": "deny:" + request}]]}})
        if not isinstance(sent, dict) or type(sent.get("message_id")) is not int:
            raise Refused("approval prompt lacks Telegram message receipt")
        self.store.prompt_sent(request, sent["message_id"])

    def expire_prompt(self, ask):
        """A timed-out prompt loses Approve/Deny and gets one Re-request button, once. A failed edit is shown in edit_error and not retried."""
        scope = ask["scope"]
        text = (f"EXPIRED (no tap in {ASK_S // 60} minutes)\nRoom: {scope.room_id}\nRepo: {scope.destination}\nFirst commit: {ask['first_oid'][:12]}\n"
                "Re-request files one new ask; approving it is still your tap. After a broker restart this button no longer works.")
        try:
            self.api(self.token, "editMessageText", {"chat_id": self.user_id, "message_id": ask["message_id"], "text": text,
                     "reply_markup": {"inline_keyboard": [[{"text": "Re-request", "callback_data": "rerequest:" + ask["request_id"]}]]}})
            self.edit_error = None
        except Refused:
            self.edit_error = "expired prompt edit failed; its old buttons still answer with a refusal"
        self.store.prompt_expired(ask["request_id"])

    def _rerequested(self, ask, message_id):
        """The old prompt after an accepted Re-request: the button goes. The new ask's own prompt follows from the delivery loop."""
        scope = ask["scope"]
        text = (f"EXPIRED, re-requested at {time.strftime('%H:%M %Z')}\nRoom: {scope.room_id}\nRepo: {scope.destination}\n"
                f"First commit: {ask['first_oid'][:12]}\nA new request follows; use its buttons.")
        try:
            self.api(self.token, "editMessageText", {"chat_id": self.user_id, "message_id": message_id, "text": text,
                                                     "reply_markup": {"inline_keyboard": []}})
            self.edit_error = None
        except Refused:
            self.edit_error = "approval message edit failed; the re-request stands"

    @staticmethod
    def _outcome_text(result):
        return {"approved": "Already approved for 24 hours; the Desk must explicitly resubmit the push.",
                "denied": "Already denied.",
                "approval_expired": "Approval expired; the Desk must explicitly resubmit for a new ask.",
                "approval_cancelled": "Approval cancelled; the Desk must review and explicitly resubmit for a new ask."}[result["status"]]

    def callback(self, callback):
        accepted = False
        recorded = "Recorded"
        request = None
        refusal = None
        action = None
        try:
            message = callback.get("message") or {}
            chat = message.get("chat") or {}
            frm = callback.get("from") or {}
            data = callback.get("data")
            match = CALLBACK.fullmatch(data) if isinstance(data, str) else None
            if (not match or frm.get("id") != self.user_id or chat.get("id") != self.user_id
                    or chat.get("type") != "private" or "inline_message_id" in callback
                    or type(message.get("message_id")) is not int):
                return False
            action, request = match.groups()
            if action == "rerequest":
                ask = self.store.rerequest(request, message["message_id"])
                accepted = True
                self._rerequested(ask, message["message_id"])
                return True
            if action == "extend":
                grant = self.store.extend(request, message["message_id"])
                accepted = True
                # Set before the edit: a committed extension is answered with its new expiry whether or not the message can be rewritten.
                recorded = f"Added 24 hours. Expires: {_when(grant['expires_utc'])}"
                self._show_grant(request, grant["room_id"], grant["destination"], grant["commit_oid"], message["message_id"])
                return True
            prior = self.store.phone_outcome(request, message["message_id"])
            if isinstance(prior, dict):
                refusal = self._outcome_text(prior)
                return False
            refusal = self.store.callback_refusal(request, callback.get("id"), message["message_id"])
            if isinstance(refusal, str):
                return False
            ask = self.store.lookup_pending(request)
            self.store.consume(request, action, message["message_id"])
            accepted = True
            if self._confirm(action, request, ask, message["message_id"]):
                self.store.confirmed(request)
            else:
                self.store.prompt_edit_failed(request)
            return True
        except Refused as error:
            if action in ("rerequest", "extend"):
                refusal = str(error)              # a refused Re-request or Add is shown on the phone only; no room outbox row
            elif request is not None:
                refusal = self.store.callback_refusal(request, callback.get("id"), message["message_id"], error)
                prior = self.store.phone_outcome(request, message["message_id"])
                if isinstance(prior, dict):
                    refusal = self._outcome_text(prior)
            return False
        except Exception:
            if request is None:
                raise
            refusal = (ADD_REFUSALS["failed"] if action == "extend" else
                       self.store.callback_refusal(request, callback.get("id"), message["message_id"], "processing_failed"))
            return False
        finally:
            # Telegram's callback id only clears the spinner; it cannot open a grant.
            callback_id = callback.get("id")
            if isinstance(callback_id, str):
                text = recorded if accepted else "Refused: expired or mismatched"
                if not accepted and isinstance(refusal, str):
                    text = refusal
                try:
                    self.api(self.token, "answerCallbackQuery", {"callback_query_id": callback_id,
                             "text": text})
                except Refused:
                    pass  # Decision is already durable; a failed spinner reply cannot roll it back.

    def _edit(self, message_id, text, keyboard):
        """Rewrite one decided prompt. A failed edit leaves the decision standing and shows in edit_error."""
        try:
            self.api(self.token, "editMessageText", {"chat_id": self.user_id, "message_id": message_id, "text": text,
                                                     "reply_markup": {"inline_keyboard": keyboard}})
            self.edit_error = None
            return True
        except Refused:
            self.edit_error = "approval message edit failed; the decision stands"
            return False

    def _show_grant(self, request, room, destination, commit, message_id):
        """An approved prompt, always drawn from the broker's CURRENT grant: its expiry and the Add button while it is live, so a late
        edit never puts an older expiry back over an extension."""
        expires = self.store.grant_expiry(request)
        text = (f"APPROVED\nRoom: {room}\nRepo: {destination}\nFirst commit: {commit[:12]}\n"
                + ("This grant is no longer live." if expires is None else f"Expires: {_when(expires)}"))
        keyboard = [] if expires is None else [[{"text": "Add 24 hours", "callback_data": "extend:" + request}]]
        return self._edit(message_id, text, keyboard)

    def _confirm(self, action, request, ask, message_id):
        """The owner's accepted tap, shown on the prompt itself: the verdict replaces the text. Only an accepted decision gets here, so a
        replayed or refused tap never rewrites it."""
        scope = ask["scope"]
        if action == "approve":
            return self._show_grant(request, scope.room_id, scope.destination, ask["first_oid"], message_id)
        return self._edit(message_id, f"DENIED\nRoom: {scope.room_id}\nRepo: {scope.destination}\nFirst commit: {ask['first_oid'][:12]}\n"
                                      f"At: {time.strftime('%H:%M %Z')}", [])

    def settle(self, result):
        """Edit one terminal prompt; only a confirmed edit returns a delivery receipt."""
        status = result["status"]
        if status == "approved":
            done = self._show_grant(result["attempt_id"], result["room_id"], result["destination"], result["commit_oid"], result["message_id"])
        else:
            done = self._edit(result["message_id"], f"{'DENIED' if status == 'denied' else 'CANCELLED'}\nRoom: {result['room_id']}\n"
                              f"Repo: {result['destination']}\nFirst commit: {result['commit_oid'][:12]}\n{result['reason']}", [])
        return str(result["message_id"]) if done else None

    def poll(self):
        updates = self.api(self.token, "getUpdates", {"offset": self.offset, "timeout": 25,
                                                      "allowed_updates": ["callback_query"]})
        for update in updates:
            self.offset = update["update_id"] + 1        # first: an update that raises is skipped, never replayed forever
            if isinstance(update.get("callback_query"), dict):
                self.callback(update["callback_query"])

    def mirror(self, row):
        sent = self.api(self.token, "sendMessage", {"chat_id": self.user_id, "text": summary(row.get("body"))})
        if not isinstance(sent, dict) or type(sent.get("message_id")) is not int:
            raise Refused("phone mirror lacks Telegram receipt")
        return str(sent["message_id"])
