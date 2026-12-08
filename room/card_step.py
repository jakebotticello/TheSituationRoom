"""P46-10 (the Create Room flow's card step): writes the room's starter anchor card and stays `waiting` until it is reviewed.

    prepare   the registered room's name, arc, foundation and the universal folder the card's hashes come from (read, no effect)
    apply     room/starter_card.write: a card already there is kept, never replaced; then one Steward `say` to the new room's OC carrying the
              review steps (nothing else tells it, G119), under one receipt per create so the room runs it once
    readback  starter_card.read_state: the card against the files on disk now
    verdict   `done` only for a PASS card whose sources are exactly the current files; otherwise `waiting`, with the state and the review
              steps as the prompt, so the flow cannot read green on a starter nobody reviewed (checklist row 15)

Once the ask is `sent` the wait names no prompt, so the watch re-reads the card each tick (a judged step reads back without applying again: no
second ask, no rewrite) and the flow goes on to Verify by itself when the card reads reviewed; a Resume is only recovery after the watch window
ended. A wait that still names a prompt (the ask never made, `pending` or `unconfirmed`) is re-judged by a person's Resume, never by the watch.
The reviewers are the new room's own OC and revw, not the owner. Echo and prompt are path-relative to the project.

The ask is proved only by a 200 whose receipt id is ours and whose outcome is `ok` (`asked: sent`). A link error leaves it `unconfirmed` and a
409 "intent with no outcome" leaves it `pending` (the room must reconcile that receipt in its log; a Resume only asks again). Both end the verdict
`waiting` with again=True, and provenance says `none` until the ask is `sent` (or the card is reviewed), so a Resume reaches apply, keeps the
card and asks again under the same receipt. Any other answer is `refused` and fails the step by name. HOME card_step: a refusal the room
recorded replays on the same receipt, so a fresh receipt for it waits for TRIGGER: one recorded refusal seen live.

NO REVIEWER (P49-69): in a room with no REV seat nobody can give that review, so the step ends `skipped` with echo `skip: no reviewer`,
writes no PASS and sends no ask; an anchor already reads every file whole without a reviewed card. It takes proof from both the roster seed
and the room's own configured seat list (`_no_reviewer`), and the same test is applied when a waiting record is judged again.
"""
import hashlib
import os

from . import canon, config, registry, roomconfig, roster_seed, starter_card, steward_link
from .create_flow import Result, Step, StepError, done, failed

STEPS = ("the OC rewrites each FILL IN section of {rel} so it carries that file's operative rules, revw reviews it, and the OC sets its "
         "`review:` line to `PASS revw room:<id>` (refresh any stale hash under `sources:` first)")
REVIEW = STEPS + "; then Resume"
ASK = ("This room's Create flow wrote its starter anchor card and is waiting on its review: " + STEPS + ". The flow continues by itself once the "
       "card reads reviewed; a Resume is only needed if its watch window ended first")
OC = roomconfig.NEW_ROOM_OC
NO_REVIEWER = "no reviewer"                  # the one card skip Verify accepts
NO_REVIEWER_WHY = "no reviewer: this room has no REV seat, so there is no card review to wait for; anchors read every file whole"


def _skip(echo=None):
    return Result("skipped", NO_REVIEWER_WHY, {**(echo or {}), "skip": NO_REVIEWER})


def universal_root():
    """The folder the card's two universal hashes are read from: this daemon's pinned snapshot, else its configured source."""
    sources = {"universal": config.CANON_SOURCES[config.PROJECT]["universal"]}
    return canon.universal_root(sources, canon.universal_info(sources))


def relative(path, project_dir):
    """The card's path as the page shows it: under the project when it is, else from its own `anchors` folder."""
    rel = os.path.relpath(path, project_dir).replace("\\", "/")
    return rel if not rel.startswith("..") else "/".join(path.replace("\\", "/").split("/")[-3:])


def state_of(record):
    """The card's state read live from the card step's recorded intent, for the flow's Verify: `not built` (the record has no card step),
    NO_REVIEWER (the step ended on that skip; `kept` when an interrupted run adopted it), `not started` (no intent yet), `unknown` (a source
    cannot be read), else starter_card's state. Verify reads green only for `reviewed` and NO_REVIEWER."""
    rec = next((step for step in record["steps"] if step["step"] == "card"), None)
    if rec is None:
        return "not built"
    if rec["state"] in ("skipped", "kept") and (rec["echo"] or {}).get("skip") == NO_REVIEWER:
        return NO_REVIEWER
    if not rec["intent"]:
        return "not started"
    try:
        return starter_card.read_state(rec["intent"]["path"], rec["intent"]["foundation"], rec["intent"]["universal"])["state"]
    except (canon.CanonError, OSError):
        return "unknown"


def receipt_id(create_id):
    """32 lowercase hex, stable for one create: the Steward link's once-per-receipt key for the card's ask."""
    return hashlib.sha256(f"{create_id}:card:say".encode("utf-8")).hexdigest()[:32]


def _prior_asked(ctx):
    return ((ctx.prior("card") or {}).get("echo") or {}).get("asked")


class CardStep(Step):
    name = "card"

    def __init__(self, call=steward_link.call):
        self.call = call

    def _ask(self, ctx, intent):
        """-> `sent`, `unconfirmed (kind)`, `pending` or `refused (text)`: what the one say to the new OC did. Never raises."""
        receipt = receipt_id(ctx.create_id)
        try:
            status, answer, _ = self.call(ctx.room_id, "say", {"to": OC, "body": ASK.format(rel=intent["rel"])}, receipt_id=receipt)
        except steward_link.StewardLinkError as exc:
            return f"unconfirmed ({exc.kind})"
        answer = answer if isinstance(answer, dict) else {}
        if status == 200 and answer.get("outcome") == "ok" and (answer.get("receipt") or {}).get("id") == receipt:
            return "sent"
        said = next((s for s in (answer.get("detail"), answer.get("error")) if isinstance(s, str) and s), f"the room answered {status}")
        return "pending" if status == 409 and "no outcome yet" in said else f"refused ({said[:120]})"

    def _no_reviewer(self, ctx):
        """True only when the room's roster seed and its own configured seat list both read whole and neither holds a REV. A missing or
        unreadable one is no proof, and a configured seat counts whether or not it is running. The seed is read first, so a room seeded with a
        reviewer is never called."""
        try:
            row = registry.get(ctx.room_id)
            seeded = roster_seed.load(row["room_home"], row["project_dir"], roomconfig.current())
            if seeded is None or any("REV" in chair.roles for chair in seeded.values()):
                return False
            status, answer, _ = self.call(ctx.room_id, "state")
        except (KeyError, registry.RegistryError, roomconfig.RoomConfigError, steward_link.StewardLinkError):
            return False
        data = answer.get("data") if status == 200 and isinstance(answer, dict) else None
        seats = data.get("seats") if isinstance(data, dict) else None
        if not isinstance(seats, dict):
            return False
        roles = [seat.get("roles") if isinstance(seat, dict) else None for seat in seats.values()]
        return all(isinstance(held, list) for held in roles) and any("OC" in held for held in roles) and not any("REV" in held for held in roles)

    def prepare(self, ctx):
        if self._no_reviewer(ctx):
            return _skip()
        row = registry.get(ctx.room_id)
        if not row["canon_foundation"]:
            raise StepError(409, "the room has no canon foundation configured, so no starter card can be built; configure it and Resume")
        path = starter_card.card_path(row["canon_foundation"], row["arc"])
        return {"project": row["display_name"], "foundation": row["canon_foundation"], "path": path,
                "rel": relative(path, row["project_dir"]), "universal": universal_root()}

    def apply(self, ctx, intent):
        text = starter_card.build(intent["project"], intent["foundation"], intent["universal"])
        card = starter_card.write(intent["path"], text)
        # nothing to ask: a PASS card was already there, or no reviewer could answer one
        if self.readback(ctx, intent).get("state") == "reviewed" or self._no_reviewer(ctx):
            return {"card": card}
        return {"card": card, "asked": self._ask(ctx, intent)}

    def readback(self, ctx, intent):
        try:
            return starter_card.read_state(intent["path"], intent["foundation"], intent["universal"])
        except (canon.CanonError, OSError) as exc:
            return {"unknown": f"{type(exc).__name__}: {exc}"}

    def provenance(self, ctx, intent, observed):
        """A card that is there is kept, whoever wrote it, but it is ours to adopt only when it is reviewed or the OC was asked: an unreviewed
        card whose ask is not `sent` (or never recorded) goes through apply again, which keeps the card and asks under the same receipt."""
        if observed.get("state") in (None, "absent"):
            return "none"
        return "ours" if observed["state"] == "reviewed" or _prior_asked(ctx) == "sent" else "none"

    def adopted(self, ctx, intent, observed):
        return {"card": "kept", **({"asked": "sent"} if _prior_asked(ctx) == "sent" else {})}

    def verdict(self, ctx, intent, applied, observed):
        if "unknown" in observed:
            return failed(f"the card's sources could not be read: {observed['unknown']}")
        state = observed["state"]
        asked = applied.get("asked")                              # absent in a record written before the ask existed: judged as before, never asked
        echo = {"card": intent["rel"], "state": state, "review": observed["review"], "written": applied.get("card") == "written",
                "stale": observed["stale"], "uncovered": observed["uncovered"], **({"asked": asked} if asked else {})}
        if state == "absent":
            return failed("the card is not there after the write", echo)
        if state == "reviewed":
            return done(echo)
        if self._no_reviewer(ctx):                                # also frees a record that was already waiting: it is judged, never prepared again
            return _skip(echo)
        why ={"starter": "the starter card is written and unreviewed",
               "pending": f"the card's review line is `{observed['review']}`, not a PASS",
               "stale": "the reviewed card no longer matches its sources: "
                        f"{', '.join(observed['stale'] + observed['uncovered'])}"}[state]
        prompt = REVIEW.format(rel=intent["rel"])
        if asked is None:
            return Result("waiting", why, echo, prompt)
        if asked == "sent":                                       # no prompt: the OC has the steps, and the watch re-reads the card until it is reviewed
            return Result("waiting", f"{why}; {OC} was asked to fill it in", echo)
        if asked == "pending":
            return Result("waiting", f"{why}; the room holds an ask to {OC} with no recorded outcome: it needs reconciling in the room log, "
                                     "and a Resume only asks again", echo, prompt, True)
        if asked.startswith("unconfirmed"):
            return Result("waiting", f"{why}; the ask to {OC} was not confirmed {asked[12:]}: Resume asks again under the same receipt", echo, prompt, True)
        return failed(f"{why}; the ask to {OC} was {asked}", echo)
