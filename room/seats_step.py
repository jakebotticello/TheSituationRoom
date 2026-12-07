"""P46-3 part 2 (G119): the Create Room flow's seats step. The roster the registry step seeded is started, and the step is green only when
each seeded seat has booted FROM the foundation the project held when the step prepared.

    prepare   the seeded seats and the foundation docs in the folder the room is registered with (name and sha256), read once; a room
              registered with no foundation folder fails here, by name.
    apply     each seat is started through the Steward link's `seat_op` {seat, op: start}, one receipt per create and seat (a repeat of the
              same receipt is the room's recorded answer, never a second start). A refusal is recorded and the readback decides: a seat that is up
              (presence "room") keeps waiting for its ack; one the room's seat list shows vacant and not booted fails the step, and a person's
              Resume asks that start again under a receipt salted with the step's attempt (receipt_id; _salts), for that seat only. A missing,
              relay or other row is unknown, never vacant. The room's `pending:` answer (an intent with no outcome) is not a refusal: it keeps
              its receipt and a person resolves it. A link error of ANY kind (even a timeout that may have acted) leaves the start unconfirmed, and the
              verdict asks again under the same receipt: the room runs a receipt once (steward_link.once; steward_seat._admit answers a
              repeat with the recorded outcome and a pending one with a 409, never a second start), so a retry cannot double-start (revw 992475 F1).
    readback  the room's own `state` (seating rows) and, per seat, `read anchor` (the newest accepted boot ack's docs).
    verdict   per seat: seating.booted is true AND the anchor answer is for THIS seat AND its generation equals the seat's seating
              generation AND every expected foundation doc is in the boot manifest with the same name, mode `read` and sha256. Anything
              missing, unreadable or different keeps the step `waiting` and names it. Never green on a seat that is merely running, and never
              on a hash that is not bound to the expected document (qc_a 987719).

The OC is a seeded seat like the others: starting it is a vacant-only start, so a seat the room already started answers a refusal that
the readback then proves out. Echo carries seat ids and counts only, never a path.

G121: when exactly one seeded seat holds the OC role in the room's own seat list (oc_seat, never a name), only that seat gates the step: it
is green once the OC is proved, waiting while it is not, failed when its start was refused and it is vacant. The other seats are named in
the echo (`others`, "booting: <why>" or "not started: <why>") and never gate, except that a start still unconfirmed on a seat not proved
keeps the step waiting so it is asked again. A non-OC anchor that will not read is that seat's unknown, never the whole readback's. With no
single OC in the seat list every seat gates, as before, and the reason says so.
"""
import hashlib
import pathlib

from . import canon, steward_link
from .create_flow import Result, Step, done, failed

READ_MODE = "read"          # a foundation doc the first anchor must have READ in full, not indexed
REASON_CHARS = 300          # the room's refusal reason is kept to this many characters; past it, a word-boundary cut that ends with an ellipsis


def _reason(text):
    """`text` whole when it fits REASON_CHARS, else cut at the last word boundary inside it and ended with an ellipsis, never mid-word."""
    if len(text) <= REASON_CHARS:
        return text
    return text[:REASON_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


def receipt_id(create_id, seat, salt=None):
    """32 lowercase hex, stable for one create and seat: the Steward link's once-per-receipt key. A `salt` (a Resume's attempt number, only
    after the room recorded a refusal for this seat) makes a new key, so the room asks the start again."""
    return hashlib.sha256(f"{create_id}:{seat}{f':{salt}' if salt else ''}".encode("utf-8")).hexdigest()[:32]


def expected_foundation(folder):
    """[{name, sha256}] for each top-level .md in `folder` (canon._mds, the rule the boot applies), sorted, the sha256 of its raw bytes as the
    manifest hashes it; [] when there are none or the folder will not list. HOME: a public canon API, with scaffold.foundation_docs (qc_a 987539)."""
    try:
        names = canon._mds(pathlib.Path(folder), "foundation")
    except canon.CanonError:
        return []
    return [{"name": name, "sha256": canon.sha256_bytes((pathlib.Path(folder) / name).read_bytes())} for name in names]


def _data(answer):
    return answer.get("data") if isinstance(answer, dict) and isinstance(answer.get("data"), dict) else None


def _judge(seat, row, anchor, expected):
    """-> None when this seat is proved booted from the expected foundation, else one plain reason."""
    if row is None:
        return "it is not in the room's seat list yet"
    if row.get("booted") is not True:
        return "it has not acked its boot"
    if not isinstance(anchor, dict) or "docs" not in anchor:
        return f"its boot manifest is unknown ({(anchor or {}).get('unknown', 'not read')})"
    if anchor.get("chair") != seat:
        return f"its boot manifest answer is for chair {anchor.get('chair')!r}, not this seat"
    if type(anchor.get("generation")) is not int or anchor["generation"] != row.get("generation"):
        return f"its boot ack is generation {anchor.get('generation')} but the seat is generation {row.get('generation')}"
    held = {(d.get("name"), d.get("mode"), d.get("sha256")) for d in anchor["docs"] if isinstance(d, dict)}
    wrong = [doc["name"] for doc in expected if (doc["name"], READ_MODE, doc["sha256"]) not in held]
    return f"its boot manifest does not carry these foundation docs read with the hash this create expected: {', '.join(wrong)}" if wrong else None


def oc_seat(seats, rows):
    """The one seeded seat whose seating row holds the OC role (rows: the room's seat list), else None: no OC row, or more than one, is no OC to
    gate on and the caller gates every seat."""
    held = [row["chair"] for row in rows if isinstance(row, dict) and row.get("chair") in seats and "OC" in (row.get("roles") or ())]
    return held[0] if len(held) == 1 else None


def _vacant(row):
    """True only for a seat the room's own seat list shows vacant and not booted. A missing row, a relay row or any other presence is unknown or
    running: it is never proof the seat can be started again (a running seat that has not acked yet is presence "room")."""
    return isinstance(row, dict) and row.get("presence") == "vacant" and row.get("booted") is False


def _note(how):
    """What a seat's start did, as a gap's tail: an unconfirmed start (a link error) is asked again under the same receipt; a refusal names the room's
    reason; a pending receipt (an intent with no outcome) is left to a person."""
    if how.startswith("unconfirmed"):
        return f" (its start was not confirmed, {how[13:-1]}: asked again under the same receipt)"
    if how.startswith("pending"):
        return " (its start is pending on the room, which re-runs nothing: it is not asked again under a new receipt)"
    return f" (its start was refused, {how[9:-1]})" if how.startswith("refused") else ""


def _other(why, how, row):
    """A non-gating seat's line in the done echo: a start the room refused on a vacant seat is "not started", anything else is still "booting"."""
    return f"not started: {why}{_note(how)}" if how.startswith("refused") and _vacant(row) else f"booting: {why}"


def _salts(ctx):
    """{seat: salt} for the starts that need a receipt of their own: the salts already in use (a retry of one keeps its receipt), plus, on a
    person's Resume, a new one for each seat the last verdict failed on a refusal."""
    row = ctx.prior("seats") or {}
    echo = row.get("echo") or {}
    salts = dict(echo.get("salt") or {})
    if ctx.resume:
        salts.update({seat: row.get("attempt") for seat in echo.get("refused") or ()})
    return salts


class SeatsStep(Step):
    name = "seats"

    def prepare(self, ctx):
        prior = ctx.prior("registry") or {}
        made = prior.get("applied") or {}
        seats, sha = made.get("seats"), made.get("roster_sha")
        if not (isinstance(seats, list) and seats and all(isinstance(s, str) for s in seats) and isinstance(sha, str) and made.get("room_id")):
            return failed("the registry step recorded no roster seed, so there are no seats to start")
        entry = made.get("entry") or {}
        folder = entry.get("canon_foundation")
        if not folder:                                         # the room serves no foundation: its seats' first anchor will never carry one
            return failed("the room was registered with no foundation folder, so its seats' first anchor has no foundation to be matched against")
        expected = expected_foundation(folder)
        if not expected:
            return failed("the project's canon/foundation holds no .md file, so the seats' first anchor has nothing to be matched against")
        return {"room_id": made["room_id"], "seats": list(seats), "roster_sha": sha, "foundation": expected}

    def apply(self, ctx, intent):
        asked, salts = {}, _salts(ctx)
        for seat in intent["seats"]:
            try:
                status, answer, _ = steward_link.call(intent["room_id"], "seat_op", {"seat": seat, "op": "start"},
                                                      receipt_id=receipt_id(ctx.create_id, seat, salts.get(seat)))
            except steward_link.StewardLinkError as exc:
                asked[seat] = f"unconfirmed ({exc.kind})"
                continue
            said = [answer.get(k) for k in ("detail", "error")] if isinstance(answer, dict) else []
            pending = any(isinstance(s, str) and s.startswith("pending:") for s in said)       # steward_seat._admit: an intent with no outcome, never re-run, not a refusal
            asked[seat] = "started" if status == 200 and isinstance(answer, dict) and answer.get("outcome") == "started" else (
                f"{'pending' if pending else 'refused'} ({_reason(next((s for s in said if isinstance(s, str) and s), 'no reason given'))})")
        return {"asked": asked, "salt": salts}

    def readback(self, ctx, intent):
        try:
            status, answer, _ = steward_link.call(intent["room_id"], "state")
            rows = (_data(answer) or {}).get("seating")
            if status != 200 or not isinstance(rows, list):
                return {"unreadable": f"the room's seat list answered {status} without rows"}
            seating = {r["chair"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("chair"), str)}
            oc, anchors = oc_seat(intent["seats"], seating.values()), {}
            for seat in intent["seats"]:
                try:
                    code, reply, _ = steward_link.call(intent["room_id"], "read", {"kind": "anchor", "params": {"chair": seat}})
                except steward_link.StewardLinkError as exc:
                    if oc is None or seat == oc:                 # only the OC (or, with no single OC, every seat) can make the readback unreadable
                        raise
                    anchors[seat] = {"unknown": f"read anchor could not be read ({exc.kind})"}
                    continue
                anchors[seat] = _data(reply) if code == 200 and _data(reply) is not None else {"unknown": f"read anchor answered {code}"}
        except steward_link.StewardLinkError as exc:
            return {"unreadable": f"the room could not be read ({exc.kind})"}
        return {"seating": seating, "anchors": anchors}

    def verdict(self, ctx, intent, applied, observed):
        asked = (applied or {}).get("asked") or {}
        again = any(how.startswith("unconfirmed") for how in asked.values())         # the flow clears `applied` and runs apply again, same receipts
        salt = {"salt": applied["salt"]} if (applied or {}).get("salt") else {}         # the receipts in use ride the echo, so a retry asks under the same one
        if "unreadable" in observed:
            return Result("waiting", observed["unreadable"], salt or None, None, again)
        gaps = {seat: _judge(seat, observed["seating"].get(seat), observed["anchors"].get(seat), intent["foundation"]) for seat in intent["seats"]}
        oc = oc_seat(intent["seats"], observed["seating"].values())
        open_ = {seat: why for seat, why in gaps.items() if why and oc in (None, seat)}              # the OC alone gates, or every seat with no single OC
        others = {seat: why for seat, why in gaps.items() if why and seat not in open_}
        if not open_:
            stuck = sorted(seat for seat in others if asked.get(seat, "").startswith("unconfirmed"))      # a start that may not have happened is asked again
            if stuck:
                return Result("waiting", "the OC is proved booted; these seats' starts are not confirmed: " + ", ".join(stuck), salt or None, None, True)
            return done({"seats": sorted(intent["seats"]), "booted": len(gaps) - len(others), "foundation_docs": len(intent["foundation"]),
                         **({"oc": oc, "others": {seat: _other(why, asked.get(seat, ""), observed["seating"].get(seat)) for seat, why in sorted(others.items())}}
                            if others else {})})
        every = "" if oc else "; no single OC seat in the room's seat list, so every seat is gated"
        refused = sorted(seat for seat in open_ if asked.get(seat, "").startswith("refused") and _vacant(observed["seating"].get(seat)))
        if refused:                                            # a Resume asks these again, each under a receipt of its own
            return failed("seats refused their start and are not running: " + "; ".join(f"{seat}{_note(asked[seat])}" for seat in refused)
                          + ". Resume asks the start again" + every, {"refused": refused, **salt})
        return Result("waiting", "seats not proved booted: " + "; ".join(f"{seat} {why}{_note(asked.get(seat, ''))}" for seat, why in sorted(open_.items())) + every,
                      salt or None, None, again)
