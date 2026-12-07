"""Chair titles (oc room:5029): one line per CHAIR, not per session, so it survives a handoff and a new occupant
inherits it and revises it. The owner writes any chair's (POST /api/chair/title); a chair writes only its own
(mcp__room__title). Both come here, so one set of rules holds.

    titles.set_title(chair, title)   -> the stored title, or None when cleared; TitleError names what was wrong
    titles.of(chair)                 -> the title or None

Stored in one small JSON beside the chair's seating under the room's state root, keyed by chair, written atomically,
so a daemon restart keeps it. Each change is logged by the caller (`record`).
"""
import threading

from . import config, db, jsonstore

PATH = config.STATE / "chair_titles.json"
MAX_LEN = 120
_lock = threading.Lock()


class TitleError(ValueError):
    """A title the room will not store, and why: the route answers 400 with it, the tool an error."""


def _load(path):
    return {k: v for k, v in jsonstore.load(path).items() if isinstance(k, str) and isinstance(v, str)}


def of(chair, path=None):
    return _load(path or PATH).get(chair.split(".")[0]) if chair else None


def set_title(chair, title, path=None):
    """Store (or, for an empty or blank title, clear) a chair's title. -> the stored title or None.
    Trimmed; longer than MAX_LEN is refused, never cut; a control character (a newline) is refused."""
    if not isinstance(title, str):
        raise TitleError("title must be a string")
    title = title.strip()
    if len(title) > MAX_LEN:
        raise TitleError(f"title is {len(title)} characters; the most is {MAX_LEN}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in title):
        raise TitleError("title is one line: no newline or other control character")
    chair = chair.split(".")[0]              # the chair, never a generation or its `.prev`
    path = path or PATH
    with _lock:
        titles = _load(path)
        if title:
            titles[chair] = title
        else:
            titles.pop(chair, None)
        jsonstore.write_atomic(path, titles)
    return title or None


def record(log, store, arc, by, chair, title):
    """The stream's line for a change: a system event (a title is not mail), naming who set which chair's title."""
    chair = chair.split(".")[0]
    body = f"{by} set {chair}'s title: {title}" if title else f"{by} cleared {chair}'s title"
    return db.record(log, store, frm=by, to=["room"], kind="system", arc=arc, body=body,
                     meta={"event": "title", "chair": chair, "title": title})
