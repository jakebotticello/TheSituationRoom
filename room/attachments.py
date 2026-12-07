"""The owner's attachments (oc room:5179, owner room:5176: "I CAN'T ATTACH FILES/SCREENCAPS YET"): a file or screen capture
pasted or dropped into a composer is saved by the room, and the message that carries it names a local path the chair
can Read (Claude reads images natively).

    rec = attachments.save(name, content_type, data)   -> {id, path, name, type, bytes}; AttachmentError names why not
    rec = attachments.get(id)                          -> the record, or None

Stored under config.ATTACHMENTS (<ROOM_HOME>/attachments), NOT under STATE: everything under STATE is a room secret that
no chair may read (resolve.Roots.secret), so a file there could never reach the chair it was sent to. One file per
attachment, <id>.<ext>, written atomically, plus index.json (id -> record). Capped at MAX_BYTES; only the kinds in
TYPES (images, common text, pdf), judged by the file's extension, never by the name's claim alone.
"""
import mimetypes
import os
import re
import secrets
import threading

from . import config, jsonstore

MAX_BYTES = 20 * 1024 * 1024
TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".bmp": "image/bmp", ".pdf": "application/pdf",
    ".txt": "text/plain", ".md": "text/markdown", ".log": "text/plain", ".csv": "text/csv", ".json": "application/json",
    ".yaml": "text/yaml", ".yml": "text/yaml", ".toml": "text/plain", ".xml": "text/xml", ".html": "text/html",
    ".css": "text/css", ".js": "text/javascript", ".ts": "text/plain", ".py": "text/x-python", ".ps1": "text/plain",
    ".sql": "text/plain", ".diff": "text/plain", ".patch": "text/plain",
}
ID_RE = re.compile(r"^[0-9a-f]{16}$")
NAME_MAX = 200
_lock = threading.Lock()


class AttachmentError(ValueError):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


def _root():
    return config.ATTACHMENTS


def _index():
    return _root() / "index.json"


def save(name, content_type, data):
    """Store one attachment. -> its record. 400 for a missing name or a kind not in TYPES, 413 over MAX_BYTES."""
    if not isinstance(name, str) or not name.strip():
        raise AttachmentError(400, "an attachment needs its file name (?name=)")
    name = os.path.basename(name.strip().replace("\\", "/"))[:NAME_MAX]
    ext = os.path.splitext(name)[1].lower()
    if ext not in TYPES:
        raise AttachmentError(400, f"{name!r}: {ext or 'no extension'} is not a kind the room takes; it takes "
                                   f"{', '.join(sorted(TYPES))}")
    if not data:
        raise AttachmentError(400, f"{name!r} is empty")
    if len(data) > MAX_BYTES:
        raise AttachmentError(413, f"{name!r} is {len(data)} bytes, over the {MAX_BYTES // (1024 * 1024)} MB cap")
    aid = secrets.token_hex(8)
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{aid}{ext}"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    rec = {"id": aid, "path": str(path), "name": name, "type": TYPES[ext], "bytes": len(data),
           "sent_type": (content_type or "").split(";")[0].strip() or mimetypes.guess_type(name)[0]}
    with _lock:
        idx = jsonstore.load(_index())
        idx[aid] = rec
        jsonstore.write_atomic(_index(), idx)
    return rec


def get(aid):
    """The record for an id the room issued whose file is still there, else None. The path is the file's own name under the CURRENT
    attachments root, whatever folder the record stored: a room whose home moved still serves what it saved there."""
    if not isinstance(aid, str) or not ID_RE.fullmatch(aid):
        return None
    rec = jsonstore.load(_index()).get(aid)
    if not isinstance(rec, dict) or not isinstance(rec.get("path"), str):
        return None
    path = _root() / os.path.basename(rec["path"].replace("\\", "/"))
    return dict(rec, path=str(path)) if path.is_file() else None


def for_message(ids):
    """A message's `attachments` from the ids its sender got back: [{path, name, type, bytes}]. 400 naming any id the
    room did not issue. At most 10 per message."""
    if ids is None:
        return []
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise AttachmentError(400, "attachments must be a list of attachment ids")
    if len(ids) > 10:
        raise AttachmentError(400, f"{len(ids)} attachments on one message; the most is 10")
    out = []
    for aid in ids:
        rec = get(aid)
        if rec is None:
            raise AttachmentError(400, f"no attachment {aid!r}: upload it first (POST /api/attachment)")
        out.append({k: rec[k] for k in ("id", "path", "name", "type", "bytes")})
    return out
