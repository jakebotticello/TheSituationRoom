"""Seat display names (oc _870, the owner: "I want to be able to rename sessions from TSaR"): a label per seat, display only.

    names.set_name(session_id, name, chair=None)  -> the stored name, or None when cleared; NameError_ names what was wrong
    names.of(session_id)                          -> the name or None
    names.for_row(chair, session_id)              -> a room chair's name, promoting a legacy per-session one; or None

It never touches `instance`, relay routing, declarations, room.toml or the vendor's own session name. The names live in
one small JSON under the room's state root, written atomically, so they survive a restart.

A room chair's name is keyed by CHAIR (`chair:<chair>`, as a title is), so a handoff's new session keeps it (P28-7). Any other
row (a relay or unjoined session) stays keyed by session id. A name saved under a session id before this is promoted to its
chair's key by `for_row` while that session is still the current one; a failed write leaves it unpromoted, still shown.
"""
import re
import threading

from . import config, jsonstore

PATH = config.STATE / "seat_names.json"
NAME_RE = re.compile(r"^[A-Za-z0-9 ._-]{1,40}$")
_lock = threading.Lock()


class NameError_(ValueError):
    """A name the room will not store, and why: the route answers 400 with it."""


def _load(path):
    return {k: v for k, v in jsonstore.load(path).items() if isinstance(k, str) and isinstance(v, str)}


def _chair_key(chair):
    return "chair:" + chair.split(".")[0]           # the chair, never a generation or its `.prev`; a UUID never starts "chair:"


def of(session_id, path=None):
    return _load(path or PATH).get(session_id) if session_id else None


def for_row(chair, session_id, path=None):
    """A room row's name: its chair's, else its session's legacy one, which is moved to the chair's key in one write so the
    next generation finds it. A write that fails leaves the session key as it was and still shows the name."""
    path = path or PATH
    key = _chair_key(chair)
    with _lock:
        names = _load(path)
        if key in names:
            return names[key]
        legacy = names.get(session_id) if session_id else None
        if legacy is None:
            return None
        try:
            jsonstore.write_atomic(path, {**{k: v for k, v in names.items() if k != session_id}, key: legacy})
        except OSError:
            pass
        return legacy


def set_name(session_id, name, path=None, chair=None):
    """Store (or, for an empty name, clear) a seat's display name. -> the stored name or None. With `chair` (a room row's) the
    name is stored under the chair's key and the session's own key is dropped; a clear drops both, so nothing comes back."""
    if not isinstance(name, str):
        raise NameError_("name must be a string")
    name = name.strip()
    if name and not NAME_RE.fullmatch(name):
        raise NameError_("name must be 1-40 characters of letters, digits, space, '.', '_' or '-'")
    path = path or PATH
    key = _chair_key(chair) if chair else session_id
    with _lock:
        names = _load(path)
        names.pop(session_id, None)
        if name:
            names[key] = name
        else:
            names.pop(key, None)
        jsonstore.write_atomic(path, names)
    return name or None
