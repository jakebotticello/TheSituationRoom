"""One-time import of the legacy librarian's canon config into the machine folder (orch#53 S3).

    python -m room.canon_import --sources <canon_sources.json> --floor <anchor_floor.json> [--dest-dir <machine folder>]    copy both (both sources are required: no default)
    python -m room.canon_import --verify [same arguments]                                                                       compare, change nothing

Both source files are validated before anything is published. Their exact bytes are then published, never re-serialized and never over
an existing file: canon_sources.json -> canon_sources.json and anchor_floor.json -> canon_floor.json (the product's name). Each copy is
read back and must equal its source; on any difference, or when the second file cannot be published, every copy this run made is
deleted, so both files import or neither does. The sources are never written. A missing or invalid source, or an occupied
destination, refuses by name. The sources file's group roots are absolute paths, so the copy needs no rewriting.

--verify compares parsed data only and prints both sha256s of each pair. Exit 0 done, 1 refused or different.
"""
import argparse
import hashlib
import json
import pathlib
import sys

from . import canon_serve
from .registry_import import RegistryError, _publish


def _sources_ok(data, path):
    groups = {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else None
    if not groups or any(not isinstance(v.get("root"), str) or not v["root"] for v in groups.values()):
        raise RegistryError(f"{path} is not a canon sources table: no group entry with a 'root'")


def _floor_ok(data, path):
    if not (isinstance(data, dict) and isinstance(data.get("floor"), list) and data["floor"]):
        raise RegistryError(f"{path} has no non-empty 'floor' list")


def _read(path, check):
    path = pathlib.Path(path)
    if not path.is_file():
        raise RegistryError(f"{path} is missing; there is nothing to import")
    try:
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise RegistryError(f"{path} will not read: {exc}") from exc
    check(data, path)
    return raw, data


def _pairs(sources, floor, dest_dir):
    # P49-13: there are no default source files; both are named by the caller, else this refuses by name.
    if not sources or not floor:
        raise RegistryError("name both source files: --sources <canon_sources.json> --floor <anchor_floor.json>")
    dest_dir = pathlib.Path(dest_dir or canon_serve.MACHINE)
    return ((pathlib.Path(sources), dest_dir / "canon_sources.json", _sources_ok),
            (pathlib.Path(floor), dest_dir / "canon_floor.json", _floor_ok))


def import_config(sources=None, floor=None, dest_dir=None):
    pairs = _pairs(sources, floor, dest_dir)
    loaded = [(source, dest, *_read(source, check), check) for source, dest, check in pairs]       # both validate before any write
    made = []
    try:
        for source, dest, raw, data, check in loaded:
            _publish(raw, dest)
            made.append(dest)
            copied_raw, copied = _read(dest, check)
            if copied_raw != raw or copied != data:
                raise RegistryError(f"{dest} read back different from {source}")
    except BaseException:
        for dest in made:
            dest.unlink(missing_ok=True)                  # ours, just created: the sources stay the one authoritative pair
        raise
    return {"action": "imported", "files": [{"source": str(s), "dest": str(d), "sha256": hashlib.sha256(r).hexdigest()}
                                            for s, d, r, _, _ in loaded]}


def verify(sources=None, floor=None, dest_dir=None):
    """-> the report; raises RegistryError when a pair's parsed data differ."""
    files = []
    for source, dest, check in _pairs(sources, floor, dest_dir):
        (old_raw, old), (new_raw, new) = _read(source, check), _read(dest, check)
        if old != new:
            raise RegistryError(f"{source} and {dest} differ")
        files.append({"source": str(source), "dest": str(dest), "source_sha256": hashlib.sha256(old_raw).hexdigest(),
                      "dest_sha256": hashlib.sha256(new_raw).hexdigest()})
    return {"action": "verified", "files": files}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--sources")
    parser.add_argument("--floor")
    parser.add_argument("--dest-dir")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = (verify if args.verify else import_config)(args.sources, args.floor, args.dest_dir)
    except (RegistryError, OSError) as exc:
        print(f"canon_import: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
