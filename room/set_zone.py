"""room.set_zone (P49-23): set the machine config's `time_zone` on a machine that is already seeded, the one key, echo-checked.

    python -m room.set_zone <IANA name>          e.g. America/Chicago, America/New_York, UTC

room.init seeds a fresh machine only and refuses a seeded one, so this is the way an existing machine names its zone (run it with that machine's zone
before the install that carries P49-23, so its rooms do not flip to the UTC default).

It refuses, by name and before any write: a name the reader's shape rule or this Python's zone data does not accept (machine_config.check_known_zone),
a machine config that is absent (run `python -m room.init` first) or that the strict reader refuses. It changes ONLY time_zone, keeps every other key
and its order, writes a temp file the reader must accept, replaces the file in one os.replace, then re-reads it and prints the key the reader holds. A
mismatch on that read-back is an error, never a success. A running room or Steward keeps the zone it read at boot; the answer says so, and that
stamps already written carry a label, not an offset, so they read in the new zone.
"""
import argparse
import json
import os
import pathlib
import sys

from . import machine_config


class SetZoneError(RuntimeError):
    """A refusal or a failed read-back. The message names the file or the key."""


def run(name, file=None):
    """Set time_zone to `name`. -> {"action": "set", "file", "time_zone": the value read back, "was"}; raises SetZoneError or MachineConfigError."""
    where = pathlib.Path(file) if file else machine_config.path()
    try:
        zone = machine_config.check_known_zone(name)
    except ValueError as exc:
        raise SetZoneError(f"time_zone {exc}") from None
    if not where.is_file():
        raise SetZoneError(f"{machine_config.FILE} is missing at {where}; this sets one key on a seeded machine: run `python -m room.init` first")
    document = machine_config.load(where)
    was = document.get(machine_config.ZONE_KEY, machine_config.DEFAULT_ZONE)
    temp = where.with_name(f".{where.name}.{os.getpid()}.tmp")
    try:
        with open(temp, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps({**document, machine_config.ZONE_KEY: zone}, indent=2) + "\n")
        machine_config.load(temp)                        # the reader must accept what is about to replace the file
        os.replace(temp, where)
    finally:
        temp.unlink(missing_ok=True)
    held = machine_config.load(where).get(machine_config.ZONE_KEY)
    if held != zone:
        raise SetZoneError(f"wrote {zone} to {where} but the reader holds {held!r}")
    return {"action": "set", "file": str(where), "time_zone": held, "was": was,
            "note": "a running room or Steward keeps its zone until restarted; stamps already written read in the new zone"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("time_zone", metavar="IANA_NAME")
    args = parser.parse_args(argv)
    try:
        result = run(args.time_zone)
    except (SetZoneError, machine_config.MachineConfigError) as exc:
        print(f"set_zone: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
