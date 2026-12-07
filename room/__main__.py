"""`python -m room` from the repo root: pollers plus the server, one command.

    python -m room --room <id>   serve that registered room on its registry port; its home is its registry row's room_home

A bare `python -m room` is refused, tsar included: a room's home comes only from its registry row. A scratch or test
room is a synthetic rooms.json (ROOM_REGISTRY) holding a scratch row with its own home, port and arc, launched with
`--room <id>`; ROOM_RELAY_ROOT moves the relay tree it writes and wakes seats from.
"""
import argparse
import os
import sys
import time

_BOOT_STARTED = time.monotonic()
_BOOT_STARTED_AT = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

from . import machine_config, preflight, registry


def _select_room(argv):
    """Resolve the instance before importing config or any module that imports it."""
    early = argparse.ArgumentParser(add_help=False)
    early.add_argument("--room")
    args, _ = early.parse_known_args(argv)
    try:
        registry.load()                # the whole registry validates first, so a collision names both rooms before any refusal
        if args.room is None and __name__ == "__main__":
            raise registry.RegistryError("pass --room <id>; a room's home comes only from its registry row")
        entry = registry.stored(args.room) if args.room else registry.get("tsar")
        if args.room:                  # a launch, not an import: the machine's first-run inputs must exist (P49-2)
            machine_config.require()
            preflight.require()        # before config is imported below: its zone binds at import (P49-4)
    except (registry.RegistryError, machine_config.MachineConfigError, preflight.PreflightError) as exc:
        raise SystemExit(f"room: not booting: {exc}") from exc
    os.environ["ROOM_TAG"] = registry.tag_of(entry)
    if args.room is None:              # an import (tests, tools), never a launch: no home is bound here
        if os.environ.get("ROOM_ARC", entry["arc"]) != entry["arc"] or os.environ.get("ROOM_ID", "tsar") != "tsar":
            raise SystemExit("room: not booting: default room id/arc must match tsar; select another room with --room")
        os.environ["ROOM_ARC"] = entry["arc"]
        return
    os.environ.update(ROOM_ID=entry["id"], ROOM_PROJECT_DIR=entry["project_dir"], ROOM_ARC=entry["arc"],
                      ROOM_PORT=str(entry["port"]), ROOM_HOME=entry["room_home"],
                      ROOM_CANON_FOUNDATION=entry["canon_foundation"] or "")


_select_room(sys.argv[1:])

from . import boot_failure, config, runtime
from .runtime import TOKEN_RE, load_config, load_or_make_token, load_seats, poller, seat_services     # noqa: F401 — their importers' path


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m room", description=__doc__)
    ap.add_argument("--port", type=int, default=config.PORT)
    ap.add_argument("--room")
    args = ap.parse_args(argv)
    if args.room and args.port != config.PORT:
        raise SystemExit("room: --room uses its registered port; do not override it with --port")
    rt = boot_failure.guarded(os.environ.get("ROOM_HOME"),
                              lambda: runtime.start(args.port, started=_BOOT_STARTED, started_at=_BOOT_STARTED_AT))
    try:
        rt.serve()
    except KeyboardInterrupt:
        pass
    finally:
        rt.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
