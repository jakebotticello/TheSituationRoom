"""The one flags override a test hands a Switchboard it builds, so Switchboard.__init__'s `flags or load_flags()` never reaches the live
switchboard_secret\\flags.json (R20: seam_run's tripwire on the profile secret roots). Populated, so it is truthy and never falls through."""
from room.flags import SWITCHBOARD_KEYS, Flags

FLAGS_OFF = Flags({name: False for name in SWITCHBOARD_KEYS}, {name: "default" for name in SWITCHBOARD_KEYS})     # never this machine's flags.json


def flags_with(**on):
    """FLAGS_OFF with the named flags True, for a test whose route is registered only when its flag is on."""
    unknown = sorted(set(on) - set(SWITCHBOARD_KEYS))
    if unknown:
        raise KeyError(f"not a switchboard flag: {unknown}")
    return Flags({name: bool(on.get(name)) for name in SWITCHBOARD_KEYS}, {name: "default" for name in SWITCHBOARD_KEYS})
