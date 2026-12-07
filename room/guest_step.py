"""P46-8 (G119): the Create Room flow's guest step. When the form names a guest, the new room gets that guest, the owner is handed ONE join
prompt, and the step is done only when the guest has joined AND the room armed its wake. It never goes green from a row that never joined.

    GuestStep   the room/create_flow.Step the flow runs after `seats`: the form keys `guest` (a guest name) and optional `guest_thread`
                (a lowercase UUID: the Codex thread the join prompt tells the guest to pass); no `guest` is `skipped`.

It talks to the NEW room only through the Steward link (steward_link.call), never its files:
    add     POST /api/steward/guest {op: add, name} with a receipt this step derives from the create id, so every apply, readback and a
            crash adoption read the same id (room/steward_guest.py makes the add once per receipt; a repeat answers the first outcome)
    invite  POST /api/steward/guest {op: invite, name}: the join prompt text (a read)
    read    POST /api/steward/read {kind: guests}: name, revoked, wake KIND, joined, added_by, unarmed_why; `complete` false is unknown

Provenance is the receipt, never a bare name match: the guest_added event's `by` is steward:<receipt>, shown as `added_by`. A row with that
value is this create's own add (a crash after the add is adopted). A row with any other added_by is a guest that already existed: it is
never this step's success, and only a Resume with adopt (the owner) can take it. A 409 pending add (an intent with no outcome) is never re-run:
the step reads back, and a pending add with no guest in the list ends `failed` by name, because the ambiguous state needs a person.
A refusal the room recorded replays on the same receipt forever, so a Resume after one (and only a Resume, only once a complete read shows no
row for the name) adds under a new receipt: the base receipt salted with a counter kept in the intent. A live row, ours or foreign, never
reaches the add, and an unread list stops first. A salted add that is then pending, or whose answer is lost, is never re-salted: the
next Resume reuses that receipt (only a fresh recorded refusal marks the intent again). The salt and the intent's receipt are saved after the add: a crash between them reads back as
a foreign row, which only a Resume with adopt takes.

Verdict, from the readback only: no guest or a revoked one is failed; a guest that has not joined is `waiting` with NO prompt id, so the
bounded watch keeps polling, and the join prompt text rides in the echo for the page; joined with a wake the room armed (codex_queue or
claude_remote) is done; joined but self_armed or none is `waiting` with the room's own reason, so the flow reads paused when the watch
ends. No token, session or path is ever read or echoed; the form-supplied thread UUID is echoed only inside the join prompt.
"""
import hashlib
import re

from . import create_flow, guests, steward_link

STEP = "guest"
FIELDS = frozenset({"guest", "guest_thread"})
ARMED = ("codex_queue", "claude_remote")      # the wake kinds a join arms; self_armed and none are the guest's own polling
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
REASON = 200


def receipt_of(create_id, salt=0):
    """The receipt id of this create's guest add: deterministic, so the intent on disk, the apply and a crash adoption share it. Salt 0 is
    the base; a higher salt is a Resume's retry of a refusal the room recorded."""
    return hashlib.sha256(f"{create_id}:{STEP}{f':{salt}' if salt else ''}".encode("utf-8")).hexdigest()[:32]


def _call(room_id, body, endpoint="guest", receipt_id=None):
    """-> (status, parsed json); a link that did not go raises steward_link.StewardLinkError (the caller names it)."""
    status, parsed, _ = steward_link.call(room_id, endpoint, body, receipt_id=receipt_id)
    return status, parsed if isinstance(parsed, dict) else {}


def _detail(parsed):
    return str(parsed.get("detail") or parsed.get("error") or "no reason given")[:REASON]


class GuestStep(create_flow.Step):
    name = STEP

    def prepare(self, ctx):
        name = ctx.form.get("guest")
        if name is None:
            return create_flow.skipped("the form asked for no guest")
        thread = ctx.form.get("guest_thread")
        if not (isinstance(name, str) and guests.NAME_RE.fullmatch(name)):
            return create_flow.failed("guest is 2-16 lowercase letters and digits, starting with a letter")
        if thread is not None and not (isinstance(thread, str) and UUID.fullmatch(thread)):
            return create_flow.failed("guest_thread is a lowercase UUID")
        return {"room_id": ctx.room_id, "name": name, "thread": thread, "receipt": receipt_of(ctx.create_id)}

    def apply(self, ctx, intent):
        """The one add. A refusal or a failed call is recorded as a fact for the verdict, never raised: the receipt makes a re-add safe. A refusal
        also marks the intent; the next run that reaches here as a Resume (provenance found no row) retries under a salted receipt."""
        if intent.pop("refused", False) and ctx.resume:        # the mark is spent by its salted attempt: a pending or lost one keeps that receipt
            intent["salt"] = intent.get("salt", 0) + 1
            intent["receipt"] = receipt_of(ctx.create_id, intent["salt"])
        try:
            status, parsed = _call(intent["room_id"], {"op": "add", "name": intent["name"]}, receipt_id=intent["receipt"])
        except steward_link.StewardLinkError as exc:
            return {"call_failed": f"{exc.kind}: {exc}"[:REASON]}
        if status == 200 and parsed.get("outcome") == "added":
            return {"added": True}
        if status == 409 and _detail(parsed).startswith("pending:"):      # the room's receipt text; a refused guest NAME may contain "pending"
            return {"pending": True}
        intent["refused"] = True
        return {"refused": _detail(parsed), "status": status}

    def readback(self, ctx, intent):
        """-> {"row": this guest's row or None} from a complete read, or {"unknown": why}: a failed, cut or malformed read is never no guest."""
        try:
            status, parsed = _call(intent["room_id"], {"kind": "guests", "params": {}}, endpoint="read")
        except steward_link.StewardLinkError as exc:
            return {"unknown": f"{exc.kind}: {exc}"[:REASON]}
        data = parsed.get("data")
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("guests"), list) or data.get("complete") is not True:
            return {"unknown": "the guest list was not served whole" + (f" ({data['unknown']})" if isinstance(data, dict) and data.get("unknown") else "")}
        rows = [row for row in data["guests"] if isinstance(row, dict) and row.get("name") == intent["name"]]
        return {"row": rows[0]} if len(rows) == 1 else {"unknown": "the guest list names this guest twice"} if rows else {"row": None}

    def provenance(self, ctx, intent, observed):
        """The runner takes only none, ours or foreign. A list that could not be read is none of them: it stops here, named, before any add, and a
        Resume reads again (the receipt would stop a double mint, but a foreign row behind an unread list must not be met by a blind add)."""
        if "unknown" in observed:
            raise create_flow.StepError(503, f"the guest list could not be read ({observed['unknown']}); Resume to read it again")
        row = observed.get("row")
        if row is None:
            return "none"
        return "ours" if row.get("added_by") == "steward:" + intent["receipt"] else "foreign"

    def adopted(self, ctx, intent, observed):
        return {"added": True, "adopted": True}

    def verdict(self, ctx, intent, applied, observed):
        name, row = intent["name"], observed.get("row")
        if applied.get("refused"):
            return create_flow.failed(f"the room did not add guest {name}: {applied['refused']}")
        if "unknown" in observed:
            return create_flow.waiting(f"the guest list could not be read ({observed['unknown']}); polling")
        if row is None:
            if applied.get("call_failed"):         # nothing is known to have reached the room: add again next pass, the receipt makes it safe
                return create_flow.Result("waiting", f"the room did not take the add ({applied['call_failed']}); adding again", None, None, True)
            return create_flow.failed(f"guest {name} is not in the room's list after the add" + (
                " (the add is pending with no outcome: an intent without a guest needs a person)" if applied.get("pending") else ""))
        if row.get("revoked") is True:
            return create_flow.failed(f"guest {name} was revoked")
        if row.get("added_by") != "steward:" + intent["receipt"] and not applied.get("adopted"):
            return create_flow.failed(f"a guest named {name} already exists and was not added by this create; Resume with adopt only after checking it")
        if row.get("joined") is not True:
            return create_flow.Result("waiting", f"waiting for guest {name} to join: give it the join prompt", self._echo(intent))
        wake, echo = row.get("wake"), {"guest": name, "joined": True, "wake": row.get("wake")}
        if wake in ARMED:
            return create_flow.done(echo)
        return create_flow.Result("waiting", f"guest {name} joined but its wake is {wake}, not armed: {row.get('unarmed_why') or 'no reason given'}"[:REASON * 2],
                                  echo)

    def _echo(self, intent):
        """The page's view while the guest has not joined: its name, and the join prompt text the room gave (never a token). An invite
        that cannot be read leaves the prompt out and says so; the step still waits."""
        echo = {"guest": intent["name"], "joined": False}
        try:
            status, parsed = _call(intent["room_id"], {"op": "invite", "name": intent["name"]})
        except steward_link.StewardLinkError as exc:
            return {**echo, "prompt_unavailable": f"{exc.kind}"}
        prompt = parsed.get("prompt") if status == 200 else None
        if not isinstance(prompt, str):
            return {**echo, "prompt_unavailable": _detail(parsed)}
        thread = f' Pass thread "{intent["thread"]}" to join.' if intent["thread"] else ""
        return {**echo, "join_prompt": prompt + thread}
