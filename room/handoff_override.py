"""The owner's temporary handoff override for the current OC generation, Claude or Codex."""

import math

from . import config, roomconfig


SAFETY_PCT = 100 - config.CC_TCP_HEADROOM  # 90% in v1; below Claude's 95% backstop.


def safety_pct(vendor):
    """The window percent a hold ends at for `vendor`: Claude's SAFETY_PCT, a Codex seat's hard-stop ceiling when that is
    lower (the hold lifts the hard stop, so it may never run a Codex seat past it). None for any other vendor: unknown."""
    if vendor == "claude":
        return SAFETY_PCT
    if vendor == "codex":
        return min(SAFETY_PCT, roomconfig.CODEX_CEILING_PCT["hard"])
    return None


def status(hold, *, generation, session, turn, pct, compactions, context_age, turn_fresh, now, safety=SAFETY_PCT):
    """Return (active, reason). An unknown safety signal ends the override closed, the ceiling `safety` included."""
    if not hold:
        return False, "none"
    if hold.get("generation") != generation or hold.get("session") != session:
        return False, "session changed"
    if now >= hold["expires_at"]:
        return False, "expired"
    if compactions is None or compactions > 0:
        return False, "compacted or compaction count unknown"
    if (type(pct) not in (int, float) or not math.isfinite(pct) or
            type(context_age) not in (int, float) or not math.isfinite(context_age) or
            context_age < 0 or context_age > config.CAP_STALE_S):
        return False, "context stale or unknown"
    if type(turn) is not int or not turn_fresh:
        return False, "turn stale or unknown"
    if type(safety) not in (int, float) or not math.isfinite(safety):
        return False, "safety ceiling unknown"
    if pct >= safety:
        return False, f"safety ceiling {safety:g}% reached"
    if hold.get("until_turn") is not None and turn >= hold["until_turn"]:
        return False, f"turn {hold['until_turn']} reached"
    if hold.get("until_pct") is not None and pct >= hold["until_pct"]:
        return False, f"context {hold['until_pct']}% reached"
    return True, None


def limits(active, lim):
    """The effective {seam, handoff, hard} for this generation, shared by the lifecycle watch and the hard stop: the
    chair's own `lim` (RoomConfig.limits_of), or none at all while the owner's hold is active."""
    return {k: float("inf") for k in lim} if active else dict(lim)
