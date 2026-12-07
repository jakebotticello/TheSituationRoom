"""One-time import of the room registry into the machine folder (P21-1 contract §1a).

    python -m room.registry_import [--source <old rooms.json>] [--dest <machine rooms.json>]    copy it, then verify the copy
    python -m room.registry_import --verify [--source ...] [--dest ...]                         compare the two, change nothing

The import validates the source's exact bytes under the source's registry lock and publishes THOSE bytes (never a
re-serialization) to the destination without overwriting anything: an existing destination refuses. It reads the destination
back and demands the same bytes and the same parsed data; on any difference it deletes the copy it just made and fails. The source
file is never written. A missing or invalid source refuses by name; no fallback row is ever imported.

--verify is for later, when either file may have legitimately changed whitespace: it compares parsed data only and prints both
sha256s as provenance. Exit 0 equal, 1 refused or different.
"""
import argparse
import hashlib
import json
import os
import pathlib
import sys
import tempfile

from . import registry

RegistryError = registry.RegistryError


def _parse(raw, path):
    """The validated registry data inside `raw`, the bytes of the file at `path`."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RegistryError(f"{path} will not read: {exc}") from exc
    registry._validate(data)
    return data


def _read(path):
    path = pathlib.Path(path)
    if not path.is_file():
        raise RegistryError(f"{path} is missing; there is nothing to import and no fallback row is trusted")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise RegistryError(f"{path} will not read: {exc}") from exc
    return raw, _parse(raw, path)


def _publish(raw, dest):
    """Write `raw` beside `dest`, then hard-link it into place: atomic, and a link onto an existing dest fails."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix="rooms-import-", suffix=".tmp", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
        try:
            os.link(temp, dest)
        except FileExistsError as exc:
            raise RegistryError(f"{dest} already exists; the import never overwrites") from exc
        except OSError as exc:
            raise RegistryError(f"{dest} was not written: {exc}") from exc
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def import_registry(source=None, dest=None):
    source = pathlib.Path(source or registry.PATH)
    dest = pathlib.Path(dest or registry.machine_path())
    _read(source)                                  # a missing or invalid source refuses before any lock file or folder is made
    with registry._locked(source):
        raw, data = _read(source)
        _publish(raw, dest)
    try:
        copied_raw, copied = _read(dest)
        if copied_raw != raw or copied != data:
            raise RegistryError(f"{dest} read back different from {source}")
    except BaseException:
        dest.unlink(missing_ok=True)              # ours, just created: the source stays the one authoritative file
        raise
    return {"action": "imported", "source": str(source), "dest": str(dest), "rooms": sorted(data["rooms"]),
            "count": len(data["rooms"]), "sha256": hashlib.sha256(raw).hexdigest()}


def verify(source=None, dest=None):
    """-> the report; raises RegistryError when the parsed data differ."""
    source = pathlib.Path(source or registry.PATH)
    dest = pathlib.Path(dest or registry.machine_path())
    (old_raw, old), (new_raw, new) = _read(source), _read(dest)
    if old != new:
        raise RegistryError(f"{source} and {dest} differ: {_diff(old, new)}")
    return {"action": "verified", "source": str(source), "dest": str(dest), "rooms": sorted(old["rooms"]),
            "count": len(old["rooms"]), "source_sha256": hashlib.sha256(old_raw).hexdigest(),
            "dest_sha256": hashlib.sha256(new_raw).hexdigest()}


def _diff(old, new):
    rooms = sorted(set(old["rooms"]) | set(new["rooms"]))
    changed = [room for room in rooms if old["rooms"].get(room) != new["rooms"].get(room)]
    if old.get("retired_homes", []) != new.get("retired_homes", []):
        changed.append("retired_homes")
    return ", ".join(changed) or "top-level fields"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--source")
    parser.add_argument("--dest")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = (verify if args.verify else import_registry)(args.source, args.dest)
    except (RegistryError, OSError) as exc:
        print(f"registry_import: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
