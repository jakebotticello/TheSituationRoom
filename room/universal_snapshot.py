"""Versioned universal canon snapshots (P21-5, switchboard contract §5): one immutable folder of full bodies per version.

    files = collect(source_dir)                      the universal source's top-level *.md plus .canon-manifest.json, read once
    info = publish(root, files, source, applied)     stage beside, verify, rename whole, flip current.txt last
    info = current(root)                             {id, dir, table}, verified, or SnapshotError naming why

Layout under a root (the machine store `machine\\universal\\`, or a room's own copy `<room_home>\\universal\\`):
    <id>\\          the bodies, .canon-manifest.json and SNAPSHOT.json {id, applied_utc, source, files: [{name, sha256, bytes}]}
    current.txt   one line, the selected id

The id is the first 16 hex of the sha256 of the sorted "name sha256 bytes" lines, so the same bytes are one version and no
counter needs coordinating. A version is never rewritten or deleted here. A body missing, added, resized or altered, a name
outside the strict set, a table that does not hash to its id, or a missing required body refuses by name; nothing is
substituted. Pure library: no HTTP, no switchboard, no room state.
"""
import hashlib
import json
import os
import pathlib
import re
import shutil

from . import canon, machine_config

MANIFEST = ".canon-manifest.json"
TABLE = "SNAPSHOT.json"
POINTER = "current.txt"
NAME = machine_config.DOC_NAME
ID = re.compile(r"[0-9a-f]{16}")
SHA = re.compile(r"[0-9a-f]{64}")
READ_CAP = 1024 * 1024                       # one body, as canon's own read bound


class SnapshotError(Exception):
    """A snapshot can't be built, published, verified or read; the message names the file and why."""


def _bytes(path):
    """One file's bytes, read once and safely: canon.check_file, the size bound, the same file before and after."""
    try:
        before = canon.check_file(path)
        if before.st_size > READ_CAP:
            raise SnapshotError(f"{path}: {before.st_size} bytes, over the {READ_CAP}-byte bound")
        with open(path, "rb") as fh:
            data = fh.read(READ_CAP + 1)
            after = os.fstat(fh.fileno())
    except (canon.CanonError, OSError) as e:
        raise SnapshotError(str(e)) from e
    if not (before.st_size == after.st_size == len(data) and before.st_mtime_ns == after.st_mtime_ns):
        raise SnapshotError(f"{path}: changed while it was read; try again")
    return data


def _entry(name, data):
    return {"name": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def snapshot_id(table):
    """The version id of a files table: [{name, sha256, bytes}, ...] in any order."""
    lines = "".join(f"{f['name']} {f['sha256']} {f['bytes']}\n" for f in sorted(table, key=lambda f: f["name"]))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()[:16]


def _check_set(bodies):
    """The strict set: names, the mandatory bodies, and a manifest of the filer's shape. -> None or SnapshotError."""
    for name in bodies:
        if name != MANIFEST and not NAME.fullmatch(name):
            raise SnapshotError(f"{name!r} is not a snapshot file name")
    try:
        required = canon.universal_docs()               # the person's own list (config.UNIVERSAL_DOCS); an empty list refuses by name
    except canon.CanonError as e:
        raise SnapshotError(str(e)) from e
    for name in (*required, MANIFEST):
        if name not in bodies:
            raise SnapshotError(f"the mandatory {name} is missing")
        if not bodies[name]:
            raise SnapshotError(f"{name} is empty")
    try:
        manifest = json.loads(bodies[MANIFEST])
    except ValueError as e:
        raise SnapshotError(f"{MANIFEST} is not JSON: {e}") from e
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        raise SnapshotError(f"{MANIFEST} is not the filer's shape (an object with a files object)")


def collect(source):
    """-> {name: bytes} of the source folder's top-level *.md and .canon-manifest.json, each read once. A folder inside it, or any
    other file, is not part of the set. Refuses a missing, empty, linked or oversize member and a set that fails _check_set."""
    try:
        names = sorted(e.name for e in os.scandir(source) if e.name == MANIFEST or e.name.lower().endswith(".md"))
    except OSError as e:
        raise SnapshotError(f"{source}: {e.strerror or e}") from e
    bodies = {}
    for name in names:
        path = os.path.join(source, name)
        if os.path.isdir(path) and not os.path.islink(path):
            continue
        bodies[name] = _bytes(path)
    _check_set(bodies)
    return bodies


def table_of(bodies):
    return [_entry(name, data) for name, data in sorted(bodies.items())]


def verify(folder, check_name=True):
    """Check one version folder whole -> its parsed table dict {id, applied_utc, source, files}. The folder holds exactly the
    table's files plus the table, each a regular file, each body's hash and size as recorded, the id the table's own hash and the
    folder's name, and the mandatory bodies present."""
    folder = pathlib.Path(folder)
    raw = _bytes(folder / TABLE)
    try:
        table = json.loads(raw)
    except ValueError as e:
        raise SnapshotError(f"{folder / TABLE}: not JSON: {e}") from e
    if not isinstance(table, dict) or set(table) != {"id", "applied_utc", "source", "files"} \
            or not isinstance(table["files"], list) or not all(isinstance(table[k], str) for k in ("id", "applied_utc", "source")):
        raise SnapshotError(f"{folder / TABLE}: not a snapshot table")
    bodies, seen = {}, set()
    for f in table["files"]:
        if not isinstance(f, dict) or set(f) != {"name", "sha256", "bytes"} or not isinstance(f["name"], str) \
                or not isinstance(f["sha256"], str) or not SHA.fullmatch(f["sha256"]) or type(f["bytes"]) is not int:
            raise SnapshotError(f"{folder / TABLE}: a files entry is malformed")
        if f["name"] in seen:
            raise SnapshotError(f"{folder / TABLE}: {f['name']} is listed twice")
        seen.add(f["name"])
    try:
        on_disk = {e.name for e in os.scandir(folder)}
    except OSError as e:
        raise SnapshotError(f"{folder}: {e.strerror or e}") from e
    if on_disk - {TABLE} != seen:
        extra, missing = sorted(on_disk - {TABLE} - seen), sorted(seen - on_disk)
        raise SnapshotError(f"{folder}: files differ from its table (extra {extra}, missing {missing})")
    for f in table["files"]:
        data = _bytes(folder / f["name"])
        if _entry(f["name"], data) != f:
            raise SnapshotError(f"{folder / f['name']}: does not match its recorded sha256 and size")
        bodies[f["name"]] = data
    _check_set(bodies)
    if not ID.fullmatch(table["id"]) or table["id"] != snapshot_id(table["files"]) or (check_name and folder.name != table["id"]):
        raise SnapshotError(f"{folder}: its id is not the hash of its table (or not its folder name)")
    return table


def _point(root, version):
    temp = root / f".{POINTER}.{os.getpid()}"
    temp.write_text(version + "\n", encoding="ascii")
    os.replace(temp, root / POINTER)


def publish(root, bodies, source, applied_utc):
    """Put `bodies` ({name: bytes}) in as one whole version and select it. -> the verified table. The folder is staged beside,
    verified, then renamed into place, so <id>\\ either exists complete or not at all; current.txt flips last. An id already
    there is verified and only reselected, never rewritten; one that does not verify refuses."""
    _check_set(bodies)
    files = table_of(bodies)
    version = snapshot_id(files)
    root = pathlib.Path(root)
    os.makedirs(root, exist_ok=True)
    dest = root / version
    if dest.exists():
        table = verify(dest)
    else:
        stage = root / f".stage-{version}-{os.getpid()}"
        shutil.rmtree(stage, ignore_errors=True)
        try:
            stage.mkdir()
            for name, data in bodies.items():
                (stage / name).write_bytes(data)
            (stage / TABLE).write_text(json.dumps({"id": version, "applied_utc": applied_utc, "source": source,
                                                   "files": files}, indent=1) + "\n", encoding="utf-8")
            table = verify(stage, check_name=False)
            if table["id"] != version:
                raise SnapshotError(f"staged {version} verified as {table['id']}")
            os.rename(stage, dest)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
    _point(root, version)
    return table


def current(root):
    """-> {id, dir, table} for the selected version, verified whole; SnapshotError names why there is none or it will not verify."""
    root = pathlib.Path(root)
    try:
        text = (root / POINTER).read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError) as e:
        raise SnapshotError(f"{root / POINTER}: {type(e).__name__}") from e
    version = text.strip()
    if not ID.fullmatch(version):
        raise SnapshotError(f"{root / POINTER} is not one snapshot id")
    return {"id": version, "dir": str(root / version), "table": verify(root / version)}
