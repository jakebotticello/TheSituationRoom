"""python -m room.universal_apply [<source>] [--root R] [--room-home H]: apply the universal canon source whole (P21-5).

Builds one snapshot from the source folder's top-level *.md and .canon-manifest.json, publishes it into the machine store
(default %LOCALAPPDATA%\\TSaR\\machine\\universal), and with --room-home also syncs that room's local copy from it. Prints the
version id and file count; exits 1, printing the refusal, on any failure. Manual operator tooling: no watcher, no HTTP write; what it
may write follows the room's and the Desk's permissions like any other command.
"""
import argparse
import datetime
import os
import pathlib
import sys

from . import config, universal_local, universal_snapshot as snap

SOURCE_LABEL = "universal"     # the table is served to rooms: it carries a label, never the source folder's machine path


def default_root():
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise snap.SnapshotError("LOCALAPPDATA is not set")
    return pathlib.Path(base) / "TSaR" / "machine" / "universal"


def apply(source, root, room_home=None, now=None):
    """-> {id, files, room_copy}: publish `source` into `root`, then the room copy when given."""
    bodies = snap.collect(source)
    table = snap.publish(root, bodies, SOURCE_LABEL, (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    if room_home:
        universal_local.sync(room_home, lambda: universal_local.machine_fetch(root))
    return {"id": table["id"], "files": len(table["files"]), "room_copy": bool(room_home)}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m room.universal_apply")
    ap.add_argument("source", nargs="?", default=config.CANON_SOURCES[config.PROJECT]["universal"])
    ap.add_argument("--root", default=None)
    ap.add_argument("--room-home", default=None)
    args = ap.parse_args(argv)
    try:
        done = apply(args.source, args.root or default_root(), args.room_home)
    except snap.SnapshotError as e:
        print(f"refused: {e}")
        return 1
    print(f"applied snapshot {done['id']}: {done['files']} files" + (" (room copy synced)" if done["room_copy"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
