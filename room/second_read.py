"""P23-6A (The_Steward.md 2.7; plan _scratch/engi7/p23_6_plan.md rev 2; orch GO 558487 under revw 558426): the Steward's second read.

The primary opens a read with its own pick sealed; the room starts the vacant Claude reviewer seat fresh; the reviewer gets the
question and the evidence, answers once, and is stopped; the room compares the two picks and routes them.

    reads = Reads(path, post, lifecycle, ref, vacancy, generation, holders)     # the steward room only (__main__)
    reads.start(chair, generation, args)   -> {read, state, reviewer}
    reads.packet(chair, generation, args)  -> {read, question, options, evidence, packet_sha}
    reads.answer(chair, generation, args)  -> {read, state, outcome, flags, to_jake}
    reads.cancel(chair, generation, args)  -> {read, state, stopped}

What a read is, and is not:
· A pick is a selection aid. The room reports "same pick" or "different pick", never agreement, and always keeps both whys.
  A read authorizes nothing: no replay, no override, no action (orch 558487).
· The seal is a best-effort commitment. The start event carries the conclusion's sha256 and never its text; the reveal shows the
  two match. That proves the primary did not move after the answer. It cannot stop a primary that leaks its view into the packet.
· Blindness is protocol-based. While a read is active the room fences the reviewer's room tools (OPEN_TOOLS, mcp.Room.call) and
  its mail (only its read's wake, bridge.unread via `withheld`). Its native file tools are not fenced: the named residual, HOME
  second_read, TRIGGER an answer that cites anything outside its packet.

Binding: a read belongs to the opening OC's (chair, generation, session) and to the reviewer's NEW (generation, session) from the
start echo. Any change in either voids an unfinished read. A void read keeps its record as history and is never compared,
revealed or acted on; the current OC may cancel it, which asks for the stop of only the reviewer generation bound to it. A daemon restart voids
every unfinished read. Each step is written before its side effect, and a step once attempted is never attempted again: nothing
spawns a second reviewer or reveals twice.
"""
import hashlib
import json
import re
import secrets
import threading

from . import jsonstore, steward

FILE = "second_read.json"
REVIEWER = steward.REVIEWER
PREFIXED_SECRET = re.compile(r"(?i)((?:bearer|token|authorization|api[_-]?key|password|secret)[\"'\s:=]+)\S+")   # plain and quoted-key; a bare sha or name is evidence, never cut
OPEN_TOOLS =("say", "inbox", "second_read")     # the reviewer's room tools mid-read: its boot ack, its wake, the read itself
OPS = {"start": {"question", "options", "evidence", "conclusion", "to_jake"}, "packet": set(),
       "answer": {"option", "alternate", "why", "flag_jake"}, "cancel": set()}
QUESTION_MAX, OPTION_MAX, WHY_MAX, EVIDENCE_MAX = 1024, 120, 2048, 24 * 1024
OPTIONS_MIN, OPTIONS_MAX = 2, 5
NONE = "none"                                    # the reviewer's pick when no option fits; it then names an alternate
SAME, DIFFERENT = "same pick", "different pick"
ACTIVE = ("starting", "open")                    # fenced: the reviewer may be booting into this read
WAKE = ("A second read is open for you. Call second_read op=packet for the question and the evidence, answer from the packet "
        "only with op=answer, and stop. Nothing else in the room is part of this read.")


class ReadError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


# ---- the fence, the one thing the hot paths read ------------------------------------------------------------------------
_fence_lock = threading.Lock()
_fence = {}                  # reviewer chair -> the one event id its mail may carry ("" until the wake is posted)


def withheld(chair):
    """bridge.unread's filter: None when `chair` is not mid-read, else the one event id it may be handed ("" for none yet).
    Published after the record is written, so the hot path never reads the file."""
    with _fence_lock:
        return _fence.get(chair)


def fenced(chair):
    return withheld(chair) is not None


def _set_fence(wake):
    with _fence_lock:
        if wake is None:
            _fence.pop(REVIEWER, None)
        else:
            _fence[REVIEWER] = wake


# ---- validation -----------------------------------------------------------------------------------------------------------
def _text(args, key, cap, required=True):
    value = args.get(key)
    if value is None and not required:
        return None
    if not (isinstance(value, str) and value.strip()):
        raise ReadError(400, f"{key} is a nonempty string")
    if len(value) > cap:
        raise ReadError(400, f"{key} is {len(value)} characters, over its {cap}")
    return PREFIXED_SECRET.sub(r"\1[redacted]", value.strip())


def _flag(args, key):
    value = args.get(key, False)
    if type(value) is not bool:
        raise ReadError(400, f"{key} is true or false")
    return value


def _packet(args):
    """-> (packet {question, options, evidence}, conclusion {option, why, flag_jake}, to_jake), or ReadError naming the field."""
    question = _text(args, "question", QUESTION_MAX)
    options = args.get("options")
    if not (isinstance(options, list) and OPTIONS_MIN <= len(options) <= OPTIONS_MAX):
        raise ReadError(400, f"options is a list of {OPTIONS_MIN} to {OPTIONS_MAX} picks")
    options = [_text({"option": o}, "option", OPTION_MAX) for o in options]
    if len({o.casefold() for o in options}) != len(options) or NONE in {o.casefold() for o in options}:
        raise ReadError(400, f"options must be distinct, and {NONE!r} is the reviewer's own pick, never an option")
    evidence = args.get("evidence")
    if not (isinstance(evidence, list) and evidence):
        raise ReadError(400, "evidence is a nonempty list of {source, text}")
    items = []
    for item in evidence:
        if not (isinstance(item, dict) and set(item) == {"source", "text"}):
            raise ReadError(400, "each evidence item is exactly {source, text}")
        items.append({"source": _text(item, "source", OPTION_MAX), "text": _text(item, "text", EVIDENCE_MAX)})
    if sum(len(i["source"]) + len(i["text"]) for i in items) > EVIDENCE_MAX:
        raise ReadError(400, f"evidence is over its {EVIDENCE_MAX} characters in all")
    conclusion = args.get("conclusion")
    if not (isinstance(conclusion, dict) and set(conclusion) <= {"option", "why", "flag_jake"}):
        raise ReadError(400, "conclusion is {option, why, flag_jake}")
    pick = _text(conclusion, "option", OPTION_MAX)        # normalized exactly like the options it must match
    if pick not in options:
        raise ReadError(400, "conclusion.option is one of the options, exactly")
    sealed = {"option": pick, "why": _text(conclusion, "why", WHY_MAX), "flag_jake": _flag(conclusion, "flag_jake")}
    return {"question": question, "options": options, "evidence": items}, sealed, _flag(args, "to_jake")


def _answer(args, options):
    pick = args.get("option")
    if pick != NONE and pick not in options:
        raise ReadError(400, f"option is one of {options}, exactly, or {NONE!r}")
    alternate = _text(args, "alternate", WHY_MAX, required=pick == NONE)
    if pick != NONE and alternate is not None:
        raise ReadError(400, f"alternate goes with option {NONE!r} only")
    return {"option": pick, "alternate": alternate, "why": _text(args, "why", WHY_MAX), "flag_jake": _flag(args, "flag_jake")}


def _sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _bound(ref, binding):
    """The occupant `ref` is exactly the one `binding` names: its generation and its session."""
    return ref is not None and (ref.generation, ref.session_id) == (binding["generation"], binding["session"])


class Reads:
    def __init__(self, path, post, lifecycle, ref, vacancy, generation, holders, defer=None):
        """post(to, kind, body, meta) -> the recorded event; lifecycle(by, op, req) -> seatreg.Seats.lifecycle's echo;
        ref(chair) -> occupancy's current OccupantRef or None; vacancy(chair) -> why it is not vacant ([] when it is);
        generation(chair) -> its current generation; holders() -> this room's OC holders; defer(fn) runs the stop off the call."""
        self.path, self.post, self.lifecycle, self.ref = path, post, lifecycle, ref
        self.vacancy, self.generation, self.holders = vacancy, generation, holders
        self.defer = defer or (lambda fn: threading.Thread(target=fn, name="second-read-stop", daemon=True).start())
        self._op = threading.RLock()                 # one op at a time: reads are rare, and a start's spawn is the long step
        self._boot()

    # ---- the record ---------------------------------------------------------------------------------------------------
    def _reads(self):
        return jsonstore.load(self.path).get("reads", {})

    def _save(self, rec):
        def put(doc):
            doc.setdefault("reads", {})[rec["id"]] = rec
        jsonstore.update(self.path, put)

    def _active(self):
        return next((r for r in self._reads().values() if r["state"] in ACTIVE), None)

    def _say(self, to, body, rec, event, **meta):
        return self.post([to], "say", body, {"event": event, "read": rec["id"], **meta})

    def _boot(self):
        """A restart voids every unfinished read, and names a reveal or stop it interrupted; nothing is retried."""
        for rec in self._reads().values():
            if rec["state"] in ACTIVE:
                self._void(rec, "the daemon restarted while it was open")
            elif rec["state"] == "unbound" and not rec.get("cleaned"):
                _set_fence("")                       # still fenced until cancel cleans it up, as before the restart
            elif rec["state"] == "answered":
                left = sorted(k for k, v in rec["steps"].items() if v != "done")
                rec.update(state="incomplete", why=f"the daemon restarted during {', '.join(left) or 'its close'}; not retried")
                self._save(rec)
                self._say(rec["opener"]["chair"], f"second read {rec['id'][:8]}: {rec['why']}. The reviewer {REVIEWER} generation "
                                                  f"{rec['reviewer']['generation']} may still be running; second_read op=cancel stops "
                                                  "exactly it if it is still current.", rec, "second_read_incomplete")

    def _void(self, rec, why):
        """Void an unfinished read: its record stays as history, unrevealed, and nothing is compared or acted on."""
        rec.update(state="void", why=why)
        self._save(rec)
        _set_fence(None)
        b = rec["reviewer"]
        cleanup = (f" The reviewer {REVIEWER} generation {b['generation']} may still be running; second_read op=cancel stops exactly it."
                   if b else "")
        self._say(rec["opener"]["chair"], f"second read {rec['id'][:8]} is void: {why}. Its record stays as history; nothing was "
                                          f"compared or revealed, and a new read needs op=start.{cleanup}", rec, "second_read_void")
        return {"read": rec["id"], "state": "void", "why": why}

    def _reconcile(self):
        """Void the active read whose opening OC or bound reviewer is no longer the exact occupant it names."""
        rec = self._active()
        if rec is None:
            return None
        o = rec["opener"]
        if o["chair"] not in self.holders() or not _bound(self.ref(o["chair"]), o):
            return self._void(rec, "the opening OC's generation or session changed")
        if rec["reviewer"] and not _bound(self.ref(REVIEWER), rec["reviewer"]):
            return self._void(rec, "the reviewer's bound generation or session is no longer current")
        return None

    def _current(self, chair, generation, what):
        """The caller's current occupant ref, when `generation` (None: a bare chair) is its own."""
        ref = self.ref(chair)
        if ref is None or (generation is not None and ref.generation != generation):
            raise ReadError(409, f"{what}: {chair} generation {generation} is not its current occupant")
        return ref

    # ---- the ops ------------------------------------------------------------------------------------------------------
    def start(self, chair, generation, args):
        packet, sealed, to_jake = _packet(args)
        with self._op:
            oc = self._current(chair, generation, "start")
            self._reconcile()
            active = self._active()
            if active:
                raise ReadError(409, f"read {active['id'][:8]} is {active['state']}: one read at a time; cancel it first")
            busy = self.vacancy(REVIEWER)
            if busy:
                raise ReadError(409, f"{REVIEWER} is not vacant ({'; '.join(busy)}): a read starts a fresh reviewer, never one "
                                     "already running")
            rec = {"id": secrets.token_hex(16), "state": "starting",
                   "opener": {"chair": chair, "generation": oc.generation, "session": oc.session_id},
                   "before": self.generation(REVIEWER), "reviewer": None, **packet, "packet_sha": _sha(packet),
                   "conclusion": sealed, "conclusion_sha": _sha(sealed), "to_jake": to_jake, "wake": None,
                   "answer": None, "outcome": None, "flags": [], "steps": {}, "why": None}
            self._save(rec)
            _set_fence("")
            self.post([chair], "system", f"second read {rec['id'][:8]} opened by {chair}: {packet['question']}",
                      {"event": "second_read_open", "read": rec["id"], "question": packet["question"], "options": packet["options"],
                       "packet_sha": rec["packet_sha"], "conclusion_sha": rec["conclusion_sha"], "opener": rec["opener"]})
            try:
                echo = self.lifecycle(chair, "start", {"name": REVIEWER})
            except Exception as e:                   # noqa: BLE001 — named, recorded, never retried
                why = getattr(e, "detail", None) or str(e) or type(e).__name__
                rec.update(state="not started", why=why)
                self._save(rec)
                _set_fence(None)
                raise ReadError(409, f"read {rec['id'][:8]} not started: {REVIEWER} did not start ({why})") from None
            spawn = echo.get("spawn") or {}
            g, session = echo.get("generation"), spawn.get("session_id")
            if not (type(g) is int and g > rec["before"] and isinstance(session, str) and session):
                rec.update(state="unbound", why=f"the start echo named generation {g!r} and session {session!r}, not a new reviewer")
                self._save(rec)                      # the fence stays until cancel cleans it up: an unbound reviewer gets no mail
                raise ReadError(409, f"read {rec['id'][:8]} unbound: {rec['why']}; cancel it, and stop {REVIEWER} generation "
                                     f"{g} with the seat tool")
            rec.update(state="open", reviewer={"chair": REVIEWER, "generation": g, "session": session, "model": spawn.get("model")})
            try:
                self._save(rec)
                rec["wake"] = self._say(REVIEWER, WAKE, rec, "second_read_wake")["id"]
                self._save(rec)
            except Exception as e:                   # noqa: BLE001 — the fence stays; the record on disk is voided at the next boot
                raise ReadError(500, f"read {rec['id'][:8]}: {REVIEWER} generation {g} started, but its binding or wake was not "
                                     f"recorded ({type(e).__name__}: {e}); cancel the read and stop that generation with the seat "
                                     "tool") from None
            _set_fence(rec["wake"])
            return {"read": rec["id"], "state": "open", "reviewer": rec["reviewer"]}

    def _bound_read(self, chair, generation, what):
        """The open read, when the caller is exactly its bound reviewer."""
        if chair != REVIEWER:
            raise ReadError(403, f"{what}: only the reviewer seat {REVIEWER} answers a read")
        self._reconcile()
        rec = self._active()
        if rec is None or rec["state"] != "open":
            raise ReadError(409, f"{what}: no read is open for you")
        if generation is not None and generation != rec["reviewer"]["generation"]:
            raise ReadError(409, f"{what}: the read is bound to {REVIEWER} generation {rec['reviewer']['generation']}, not {generation}")
        return rec

    def packet(self, chair, generation, args):
        with self._op:
            rec = self._bound_read(chair, generation, "packet")
            return {"read": rec["id"], "question": rec["question"], "options": rec["options"], "evidence": rec["evidence"],
                    "packet_sha": rec["packet_sha"]}

    def answer(self, chair, generation, args):
        with self._op:
            rec = self._bound_read(chair, generation, "answer")
            rec.update(state="answered", answer=_answer(args, rec["options"]))
            self._save(rec)
            if not _bound(self.ref(rec["opener"]["chair"]), rec["opener"]):
                return self._void(rec, "the opening OC's generation or session changed before the reveal")
            return self._finish(rec)

    def _step(self, rec, step, state):
        rec["steps"][step] = state
        self._save(rec)

    def _finish(self, rec):
        sealed, ans = rec["conclusion"], rec["answer"]
        rec["outcome"] = SAME if ans["option"] == sealed["option"] else DIFFERENT
        rec["flags"] = [side for side, said in (("primary", sealed["flag_jake"]), ("reviewer", ans["flag_jake"])) if said]
        to_jake = rec["outcome"] == DIFFERENT or bool(rec["flags"]) or rec["to_jake"]
        body, failed = self._reveal(rec), []
        for step, to, text in (("reveal", rec["opener"]["chair"], body), *((("jake", "jake", body + JAKE_TAIL),) if to_jake else ())):
            self._step(rec, step, "attempting")
            try:
                self._say(to, text, rec, "second_read_" + step, outcome=rec["outcome"], flags=rec["flags"],
                          **({"conclusion": sealed, "answer": ans} if step == "reveal" else {}))
            except Exception as e:                   # noqa: BLE001 — recorded and named; the stop still runs, and nothing is resent
                failed.append(step)
                self._step(rec, step, f"failed: {type(e).__name__}: {e}")
                continue
            self._step(rec, step, "done")
        self._step(rec, "stop", "attempting")
        self.defer(lambda: self._stop(rec))
        return {"read": rec["id"], "state": "answered", "outcome": rec["outcome"], "flags": rec["flags"], "to_jake": to_jake,
                **({"failed": failed} if failed else {})}

    def _reveal(self, rec):
        sealed, ans, b = rec["conclusion"], rec["answer"], rec["reviewer"]
        seal = "matches" if _sha(sealed) == rec["conclusion_sha"] else "DOES NOT MATCH"
        reviewer_pick = f"{NONE}, alternate: {ans['alternate']}" if ans["option"] == NONE else ans["option"]
        return "\n".join((
            f"Second read {rec['id'][:8]}: {rec['outcome']}" + (f", flagged for the owner by {' and '.join(rec['flags'])}" if rec["flags"] else ""),
            f"Question: {rec['question']}",
            "Options: " + " · ".join(rec["options"]),
            f"Primary ({rec['opener']['chair']}): {sealed['option']}. {sealed['why']}",
            f"Reviewer ({REVIEWER} generation {b['generation']}, {b.get('model') or 'model not echoed'}): {reviewer_pick}. {ans['why']}",
            f"The primary's sealed pick {seal} its sha256 {rec['conclusion_sha'][:16]} from the start; the reviewer saw packet "
            f"{rec['packet_sha'][:16]} only. A same pick is not agreement, and a read authorizes nothing."))

    def _stop(self, rec):
        """Ask for the stop of exactly the reviewer generation that answered; the answer stands either way. "closed" ends the
        read's workflow, not the occupant: a stop that later fails to prove is occupancy's stop_failed, not this record's."""
        b, by = rec["reviewer"], rec["opener"]["chair"]
        try:
            if not _bound(self.ref(REVIEWER), b):
                raise ReadError(409, f"generation {b['generation']} is no longer the current occupant; nothing was stopped")
            self.lifecycle(by, "stop", {"name": REVIEWER, "generation": b["generation"], "force": True})
            rec["steps"]["stop"] = "requested"       # occupancy begins the stop and finishes it off this call; nothing here proves it
        except Exception as e:                       # noqa: BLE001 — said to the OC, never retried
            why = getattr(e, "detail", None) or str(e) or type(e).__name__
            rec["steps"]["stop"] = f"failed: {why}"
            self._say(by, f"second read {rec['id'][:8]}: the reviewer {REVIEWER} generation {b['generation']} was not stopped "
                          f"({why}). Its answer stands; stop it with the seat tool.", rec, "second_read_stop_failed")
        finally:
            rec["state"] = "closed"
            self._save(rec)
            _set_fence(None)

    def cancel(self, chair, generation, args):
        """The current OC closes the active read, or cleans up a void one, stopping only the reviewer generation bound to it.
        `stopped` is the generation whose stop was requested; the stop itself is occupancy's and is not proven here."""
        with self._op:
            self._current(chair, generation, "cancel")
            self._reconcile()
            rec = self._active() or next((r for r in self._reads().values()
                                          if r["state"] in ("void", "unbound", "incomplete") and not r.get("cleaned")), None)
            if rec is None:
                raise ReadError(409, "cancel: no read is active or waiting on cleanup")
            b, stopped = rec["reviewer"], None
            if b and _bound(self.ref(REVIEWER), b):
                try:
                    self.lifecycle(chair, "stop", {"name": REVIEWER, "generation": b["generation"], "force": True})
                except Exception as e:               # noqa: BLE001 — nothing is marked cleaned, so cancel can be asked again
                    why = getattr(e, "detail", None) or str(e) or type(e).__name__
                    raise ReadError(409, f"cancel: {REVIEWER} generation {b['generation']} was not stopped ({why}); the read is "
                                         f"still {rec['state']}") from None
                stopped = b["generation"]
            if rec["state"] in ACTIVE:
                rec.update(state="cancelled", why=f"cancelled by {chair}")
            rec["cleaned"] = {"by": chair, "stopped": stopped}
            self._save(rec)
            _set_fence(None)
            note = "" if b else f"; no reviewer generation was bound, so nothing was stopped"
            return {"read": rec["id"], "state": rec["state"], "stopped": stopped, **({"note": note[2:]} if note else {})}


JAKE_TAIL = ("\nSealing is a best-effort commitment: it shows the primary kept its pick, not that the packet was free of its view. "
             "The Steward follows with what the difference changes and its recommendation.")
