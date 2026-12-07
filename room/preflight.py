"""room.preflight (P49-4, P49-23): the one check a launch makes before room.config is imported.

    require()      returns None, or raises PreflightError naming what is missing and the command that fixes it

room.config binds the machine config's `time_zone` at import (UTC when absent, which needs no zone data). A Windows Python ships without the IANA
zone data (the `tzdata` package), so without this check a first boot with a named zone dies inside config with a bare ZoneInfoNotFoundError. The
launch points (room.__main__ with --room, room.host.main) call it beside machine_config.require() and turn the error into their own "not booting"
refusal. It reads the zone from machine_config, which imports only the registry: it runs on a machine whose room cannot yet be imported.
"""
import zoneinfo

from . import machine_config


class PreflightError(RuntimeError):
    """A launch prerequisite is missing. The message names it and the fix."""


def require():
    zone = machine_config.load().get(machine_config.ZONE_KEY, machine_config.DEFAULT_ZONE)
    if zone == machine_config.DEFAULT_ZONE:
        return
    try:
        zoneinfo.ZoneInfo(zone)
    except zoneinfo.ZoneInfoNotFoundError:
        raise PreflightError(f"the time zone {zone} (the machine config's time_zone) is not available: either it is not an IANA zone name "
                             "(correct it with `python -m room.set_zone <name>`) or this Python has no tzdata; run `pip install tzdata` "
                             "(or `pip install -r requirements.txt` from the clone), then start again") from None
