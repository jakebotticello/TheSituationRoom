"""The switchboard's universal-snapshot routes (P21-5, contract §5): read-only, served to a room, from the machine store.

    register_routes(register, root)    register(method, path, handler, *, auth) is the router hook's (contract §0)

    GET /api/universal                 the selected snapshot's table: {id, applied_utc, source, files: [{name, sha256, bytes}]}
    GET /api/universal/body            ?id=<id>&name=<file>: that body's bytes, its sha256 in X-Sha256

Both are auth="room". A name is looked up in the snapshot's own table, never joined onto a path from the URL; every answer is
re-verified from the store, and a body is served only if the bytes read for the answer match the table row's sha256 and size, so a
damaged version refuses (500) instead of being served. A refusal's body is a fixed client-safe message; the detail (it names store
paths) goes to stderr. NOT WIRED: switchboard.py
adds this module to ROUTE_MODULES at T1's handoff; the handler shape `(request, caller) -> (status, headers, body)` and the
`request.query` dict are this module's reading of the contract and are the only things to adapt when the hook lands.
"""
import hashlib
import json
import pathlib
import sys

from . import universal_snapshot as snap

JSON = {"Content-Type": "application/json"}


def _text(status, obj):
    return status, JSON, (json.dumps(obj) + "\n").encode("utf-8")


def _refuse(status, message, detail):
    """-> a refusal whose body is `message` alone; the detail, which names store paths, goes to stderr."""
    print(f"switchboard: universal: {message}: {detail}", file=sys.stderr, flush=True)
    return _text(status, {"error": message})


def table_handler(root):
    def handle(request, caller):
        try:
            return _text(200, snap.current(root)["table"])
        except snap.SnapshotError as e:
            return _refuse(500, "universal snapshot unavailable", e)
    return handle


def body_handler(root):
    def handle(request, caller):
        query = getattr(request, "query", {}) or {}
        version, name = query.get("id"), query.get("name")
        if not isinstance(version, str) or not snap.ID.fullmatch(version) or not isinstance(name, str):
            return _text(400, {"error": "id and name are required"})
        folder = pathlib.Path(root) / version
        try:
            table = snap.verify(folder)
            row = next((f for f in table["files"] if f["name"] == name), None)
            data = snap._bytes(folder / name) if row else None
        except snap.SnapshotError as e:
            return _refuse(404 if not folder.is_dir() else 500, "no such universal snapshot" if not folder.is_dir()
                           else "universal snapshot unavailable", e)
        if row is None:
            return _text(404, {"error": "no such file in that universal snapshot"})
        if hashlib.sha256(data).hexdigest() != row["sha256"] or len(data) != row["bytes"]:
            return _refuse(500, "universal snapshot unavailable", f"{folder / name} changed after it was verified")
        return 200, {"Content-Type": "application/octet-stream", "X-Sha256": row["sha256"]}, data
    return handle


def register_routes(register, root):
    register("GET", "/api/universal", table_handler(root), auth="room")
    register("GET", "/api/universal/body", body_handler(root), auth="room")
