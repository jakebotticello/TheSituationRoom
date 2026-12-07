"""Time forms, one owner each (occ S2, oc room:9952).

    epoch(iso) -> float | None     an ISO UTC stamp (`...Z`, fractions, an offset, or naive = UTC) as epoch seconds
"""
from datetime import datetime, timezone


def epoch(iso):
    """Epoch seconds of an ISO UTC stamp, or None for anything that is not one."""
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
