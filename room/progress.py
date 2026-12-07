"""Progress (P36-32, orch#274): a titled card of 1 to 10 progress rings the arc's OC hands the owner, in the cockpit's Progress
tab. Each ring is {label, current, goal}; the card shows current over goal. Read-only for the owner: no route edits it.

The log is the store (the Lists and Commands pattern): a set or clear is a `system` line with meta.event "progress", a
record and not mail, folded in log order, so a restart loses nothing. One card per arc: a set replaces it.

    progress.check_set(args)      the `progress` tool's set arguments -> (title, rings), ProgressError by name
    progress.fold(events)         {arc: card} from the progress events IN LOG ORDER
    progress.card(events, arc)    the arc's card, or None
    progress.shown(ring)          the percentage the cockpit shows for a ring

The percentage is current / goal, clamped to 0..100 and rounded half up to a whole number. The number beside the ring, the
arc and the split tick all read this one value (`pct`); a current over its goal shows 100 and is flagged `over`.
"""
import math
import re

from . import db

EVENT = "progress"
MAX_RINGS, PAYLOAD_MAX = 10, 4000                                        # the last in UTF-8 bytes
LIMITS = {"title": 120, "label": 40}
SET_KEYS = ("title", "rings")
RING_KEYS = ("label", "current", "goal")
BAD_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class ProgressError(ValueError):
    """A progress call the room refuses. The message names what is wrong."""


def _line(value, name, where):
    if not isinstance(value, str) or not value.strip():
        raise ProgressError(f"{where}{name} is required and must be a non-blank string")
    value = value.strip()
    if len(value) > LIMITS[name] or BAD_CHARS.search(value):
        raise ProgressError(f"{where}{name} must be one line of at most {LIMITS[name]} characters")
    return value


def _number(value, name, where):
    """A real finite number: a bool, a string, NaN and infinity are refused."""
    try:
        real = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)   # an int past float range raises
    except OverflowError:
        real = False
    if not real:
        raise ProgressError(f"{where}{name} must be a finite number, got {str(value)[:40]!r}")
    return value


def check_set(args):
    """The set arguments -> (title, rings [{label, current, goal}]), exactly as given (the label trimmed)."""
    unknown = sorted(set(args) - set(SET_KEYS) - {"op"})
    if unknown:
        raise ProgressError(f"set does not take {unknown}; it takes {list(SET_KEYS)}")
    title = _line(args.get("title"), "title", "")
    rings = args.get("rings")
    if not isinstance(rings, list) or not 1 <= len(rings) <= MAX_RINGS:
        raise ProgressError(f"rings must be a list of 1 to {MAX_RINGS} rings")
    out = []
    for n, raw in enumerate(rings, 1):
        where = f"ring {n}: "
        if not isinstance(raw, dict):
            raise ProgressError(f"ring {n} must be an object")
        extra = sorted(set(raw) - set(RING_KEYS))
        if extra:
            raise ProgressError(f"{where}does not take {extra}; it takes {list(RING_KEYS)}")
        current, goal = _number(raw.get("current"), "current", where), _number(raw.get("goal"), "goal", where)
        if current < 0:
            raise ProgressError(f"{where}current must be 0 or more, got {current!r}")
        if goal < 0 or (goal == 0 and current != 0):             # 0 of 0 is an empty phase; a nonzero current over a zero goal has no fraction
            raise ProgressError(f"{where}goal must be more than 0, or 0 with current 0, got {goal!r}")
        out.append({"label": _line(raw.get("label"), "label", where), "current": current, "goal": goal})
    if len(repr(out).encode("utf-8")) > PAYLOAD_MAX:
        raise ProgressError(f"a progress card is capped at {PAYLOAD_MAX} bytes")
    return title, out


def shown(ring):
    """{pct, over} for a ring: the whole-number percentage the cockpit shows (0..100, half up) and whether current passes goal."""
    if ring["goal"] == 0:                                             # an empty phase (0 of 0): no fraction to show
        return {"pct": 0, "over": False}
    ratio = min(1.0, max(0.0, ring["current"] / ring["goal"]))        # a tiny goal makes the quotient infinite: clamp before floor, never after
    return {"pct": math.floor(ratio * 100 + 0.5), "over": ring["current"] > ring["goal"]}


def fold(events):
    """{arc: {"arc", "title", "rings", "by", "event", "seq"}} for the arcs holding a card. A set replaces the arc's card; a clear drops it."""
    cards = {}
    for ev in events:
        meta = ev.get("meta") or {}
        if meta.get("event") != EVENT:
            continue
        arc = ev.get("arc")
        if meta.get("op") == "clear":
            cards.pop(arc, None)
        elif meta.get("op") == "set":
            cards[arc] = {"arc": arc, "title": meta["title"], "rings": [dict(r, **shown(r)) for r in meta["rings"]],
                          "by": meta["chair"], "event": ev["id"], "seq": ev.get("seq") or 0}
    return cards


def card(events, arc):
    return fold(events).get(arc)


def events_of(store):
    return store.bucket(("event", EVENT))


def record(log, store, chair, arc, op, title, rings=None):
    """File one set or clear as the chair's system line; the event is returned."""
    meta = {"event": EVENT, "op": op, "chair": chair, "title": title}
    if rings is not None:
        meta["rings"] = rings
    return db.record(log, store, frm=chair, to=["room"], kind="system", arc=arc, meta=meta,
                     body=f"progress {'cleared' if op == 'clear' else 'set'}: {title}")
