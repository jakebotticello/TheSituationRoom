"""Project records keyed by arc, stored atomically under the room's state root.

An arc id is immutable; its project name, theme and paths may be updated. KEEP leaves a field unchanged.
The room's own arc resolves to the installed repo and foundation even without a stored record.
"""
import os
import re
import threading

from . import config, jsonstore, registry, service

PATH = config.STATE / "arc_identity.json"
ARC_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
NAME_RE = re.compile(r"^[A-Za-z0-9 ._&'-]{1,40}$")
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
FIELDS = ("project_name", "theme_color", "repo_root", "canon_foundation")
# The hours fields in an arc's record, kept across an identity edit; SHOWN reaches the page. seated_hours is the Agent Hours card's
# figure (seatedcard.py). agenthours.py's two, seat tenure and finished-turn time, serve the OC's hours tool and are drawn nowhere.
COUNTERS = ("agent_hours", "agent_hours_cursor", "work_hours", "work_hours_cursor", "seated_hours")
SHOWN = ("seated_hours",)
KEEP = object()
_lock = threading.Lock()


class IdentityError(ValueError):
    """A value the room will not store, and why: the route answers 400 with it."""


class ProjectError(IdentityError):
    """A project creation the room refuses."""


def load(path=None):
    return {k: v for k, v in jsonstore.load(path or PATH).items() if isinstance(k, str) and isinstance(v, dict)}


def _check(field, value):
    if value is None and field != "project_name":
        return None
    if not isinstance(value, str):
        raise IdentityError(f"{field} must be a string")
    value = value.strip()
    if not value:
        return None
    if field == "project_name" and not NAME_RE.fullmatch(value):
        raise IdentityError("project_name must be 1-40 characters of letters, digits, space or . _ & ' -")
    if field == "theme_color":
        if not COLOR_RE.fullmatch(value):
            raise IdentityError("theme_color must be #RRGGBB")
        value = value.upper()
    if field in ("repo_root", "canon_foundation"):
        if not os.path.isabs(value) or not os.path.isdir(value):
            raise IdentityError(f"{field} must be an existing absolute directory: {value}")
        value = os.path.normpath(value)
    return value


def _record(entry):
    return {f: entry.get(f) for f in FIELDS}


def _foundation():
    return service.lookup(config.PROJECT)["canon_foundation"]     # the builtin Steward has no registry row


def project(arc, path=None):
    entry = load(path).get(arc)
    if arc == config.ROOM_ARC:
        return _record({**(entry or {}), "repo_root": str(config.PROJECT_DIR), "canon_foundation": _foundation() or None})
    return _record(entry) if entry else None


def create(arc, project_name, theme_color=None, repo_root=None, canon_foundation=None, path=None):
    """Create one project record; never replace an existing arc or the room's own arc."""
    if not isinstance(arc, str) or not ARC_RE.fullmatch(arc):
        raise ProjectError(f"arc must match {ARC_RE.pattern}: {arc!r}")
    if arc == config.ROOM_ARC:
        raise ProjectError(f"{arc} is the room's own arc and already exists")
    try:
        entry = {f: _check(f, v) for f, v in zip(FIELDS, (project_name, theme_color, repo_root, canon_foundation))}
    except IdentityError as e:
        raise ProjectError(str(e)) from e
    if not entry["project_name"]:
        raise ProjectError("project_name is required")
    path = path or PATH
    with _lock:
        data = load(path)
        if arc in data:
            raise ProjectError(f"{arc} already has a project record")
        data[arc] = entry
        jsonstore.write_atomic(path, data)
    return entry


def set_identity(arc, project_name=KEEP, theme_color=KEEP, path=None, *, repo_root=KEEP, canon_foundation=KEEP):
    """Store an arc's identity; KEEP leaves a field as it is. Every value is checked before anything is written."""
    given = {f: v for f, v in zip(FIELDS, (project_name, theme_color, repo_root, canon_foundation)) if v is not KEEP}
    checked = {f: _check(f, v) for f, v in given.items()}
    path = path or PATH
    with _lock:
        data = load(path)
        entry = {f: v for f, v in dict(data.get(arc) or {}, **checked).items()
                 if (f in FIELDS and v) or f in COUNTERS}
        if entry:
            data[arc] = entry
        else:
            data.pop(arc, None)
        jsonstore.write_atomic(path, data)
    return _record(entry)


def put_seated(figures, path=None):
    """Replace every arc's `seated_hours` with `figures` ({arc: entry}), keeping the rest of each record."""
    path = path or PATH
    with _lock:
        data = load(path)
        for entry in data.values():
            entry.pop("seated_hours", None)
        for arc, entry in figures.items():
            data.setdefault(arc, {})["seated_hours"] = entry
        jsonstore.write_atomic(path, data)


def annotate(arcs, path=None):
    data = load(path)
    return [dict(a, **{f: (data.get(a.get("arc")) or {}).get(f) for f in ("project_name", "theme_color")},
                 **{k: data[a.get("arc")][k] for k in SHOWN if k in (data.get(a.get("arc")) or {})})
            if isinstance(a, dict) else a
            for a in arcs or []]
