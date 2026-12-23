"""Time forms, one owner each (occ S2, oc room:9952).

    epoch(iso) -> float | None     an ISO UTC stamp (`...Z`, fractions, an offset, or naive = UTC) as epoch seconds
    stamp_epoch(ts) -> float | None   the room's own `YYYY-MM-DDTHH:MM:SSZ` stamp only, cached; None or a str in
"""
import functools
from datetime import datetime, timezone


@functools.lru_cache(maxsize=8192)
def stamp_epoch(ts):
    try:
        text = ts or ""
        # fromisoformat is far cheaper than strptime but reads more than the room's stamp (ISO weeks, offsets, a naive
        # time as local), so only the canonical shape takes it; hour 24 stays strptime's to refuse.
        if len(text) == 20 and text[4::3] == "--T::Z" and text[11:13] != "24":
            try:
                return datetime.fromisoformat(text).timestamp()
            except ValueError:
                pass                                        # strptime has the last word: it reads non-ASCII digits too
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def epoch(iso):
    """Epoch seconds of an ISO UTC stamp, or None for anything that is not one."""
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
