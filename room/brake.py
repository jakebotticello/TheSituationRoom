"""The usage brake (oc#80: p6 §13, canon §2.9; oc g54 room:36440 on cxc2's shape room:36425). Pure: config and the
meter's collection in, a verdict out. Occupancy.spawn asks it for a FRESH spawn only, and seatreg's add asks max_chairs.

    brake.ceiling("codex")                        -> 0.9 | None (off); BrakeConfigError naming the key when it is bad
    brake.verdict("x1", "codex", 0.9, usage, now) -> None (allowed, fresh) | {"event", "text", "meta"}
    brake.max_chairs()                            -> an int | None (no cap); BrakeConfigError when it is bad

A vendor's LONG window (the most minutes it reports) is the one compared: `used_pct / 100 >= ceiling` refuses. A sample
older than config.USAGE_FRESH_S, or none at all, fails OPEN: the verdict is `brake_stale`, which the caller records and
lets through. Only a fresh sample may refuse.
"""
from datetime import datetime

from . import config, models


class BrakeConfigError(ValueError):
    pass


def key(vendor):
    return f"config.USAGE_CEILINGS[{vendor!r}]"


def _ceiling(vendor, c):
    if vendor not in models.vendors():
        raise BrakeConfigError(f"{key(vendor)}: {vendor!r} is not a vendor; the catalog holds {list(models.vendors())}")
    if c is not None and (isinstance(c, bool) or not isinstance(c, (int, float)) or not 0 <= c <= 1):
        raise BrakeConfigError(f"{key(vendor)} must be a number from 0 to 1, or None (off); it is {c!r}")
    return None if c is None else float(c)


def check(ceilings=None):
    """Every ceiling valid, or BrakeConfigError naming the first that is not."""
    for vendor, c in (config.USAGE_CEILINGS if ceilings is None else ceilings).items():
        _ceiling(vendor, c)


def ceiling(vendor):
    """The vendor's ceiling, or None: off, or a chair with no vendor this config names."""
    c = config.USAGE_CEILINGS.get(vendor)
    return None if c is None else _ceiling(vendor, c)


def max_chairs():
    cap = config.MAX_CHAIRS
    if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or cap < 1):
        raise BrakeConfigError(f"config.MAX_CHAIRS must be a whole number of at least 1, or None (no cap); it is {cap!r}")
    return cap


def _age(read_at, now):
    try:
        return now - datetime.fromisoformat(read_at).timestamp()
    except (TypeError, ValueError):
        return None


def _reading(usage, vendor, now):
    """(used_pct, age_s, window label) of the vendor's long window, or None when the meter has no reading for it."""
    for r in (usage.get("reporters") if isinstance(usage, dict) else None) or []:
        if r.get("id") != vendor:
            continue
        ws = [w for w in r.get("windows") or [] if isinstance(w.get("minutes"), int)]
        age = _age(r.get("read_at"), now)
        if not ws or age is None:
            return None
        w = max(ws, key=lambda w: w["minutes"])
        return float(w["used_pct"]), age, w.get("label") or w.get("id")
    return None


def verdict(chair, vendor, c, usage, now):
    """A fresh spawn of `chair` (whose vendor's ceiling is `c`, not None) against the meter's collection."""
    got, fresh = _reading(usage, vendor, now), config.USAGE_FRESH_S
    meta = {"vendor": vendor, "ceiling": c, "config_key": key(vendor)}
    if got is None:
        return {"event": "brake_stale", "meta": dict(meta, used_pct=None, age_s=None),
                "text": f"{chair}: {vendor} usage is unavailable, so the usage brake ({key(vendor)} = {c:g}) allows this "
                        "spawn until a fresh sample"}
    pct, age, label = got
    meta.update(used_pct=pct, age_s=round(age), window=label)
    if age > fresh:
        return {"event": "brake_stale", "meta": meta,
                "text": f"{chair}: {vendor} usage is stale ({pct:g}% of its {label} window, {age:.0f} s old; fresh is under "
                        f"{fresh} s), so the usage brake ({key(vendor)} = {c:g}) allows this spawn"}
    if pct / 100 >= c:
        return {"event": "brake_refused", "meta": meta,
                "text": f"{chair} not spawned: {vendor} is at {pct:g}% of its {label} window ({age:.0f} s old), at or past "
                        f"its ceiling {key(vendor)} = {c:g}. A resume, Restore and a handoff still go through"}
    return None
