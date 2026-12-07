"""T3 per-room feature flags (orch 492651, revw 492629): which switchboard-side features a process runs, from a file only the owner can write.

    <ROOM_HOME>\\state\\flags.json                                  one room's flags (ROOM_KEYS), read by that room only
    %LOCALAPPDATA%\\TSaR\\switchboard_secret\\flags.json            the switchboard's flags (SWITCHBOARD_KEYS)

Both sit inside the product's secret roots (resolve.Roots, resolve.secret_roots): no chair can write either, whatever its role, and a
non-OC chair cannot read either (an OC holder's native Read may open a room's state\\, never the switchboard_secret folder). So a flag changes
only when the owner, outside any seat, edits the file, and takes effect at that process's next start.

load() is strict and boot-time. No file means every flag takes its default: off, unless the caller passes `defaults` (a room does, so its
letters are on with no hand-written file; a stated false in the file turns one off). A file must be a JSON object of known names with true/false values: an
unreadable file, bad JSON, a non-object, an unknown name or a non-boolean raises FlagsError naming the file and the key, so the process
refuses to boot rather than guess. The environment variable named in `keys` stays as a test override that can only force a flag ON, never
off. describe() is the one boot line naming each flag's effective value and where it came from (file, env or default).
"""
import json
import os
import pathlib

FILE = "flags.json"
ROOM_KEYS = {"letters_in": "ROOM_LETTERS_IN", "letters_out": "ROOM_LETTERS_OUT",
             "telegram_via_switchboard": "ROOM_TELEGRAM_VIA_SWITCHBOARD"}
ROOM_DEFAULTS = {"letters_in": True, "letters_out": True, "telegram_via_switchboard": False}     # a room joins room-to-room mail at creation
SWITCHBOARD_KEYS = {"letters": "SWITCHBOARD_LETTERS", "telegram": "SWITCHBOARD_TELEGRAM", "universal": "SWITCHBOARD_UNIVERSAL",
                    "canon": "SWITCHBOARD_CANON"}


class FlagsError(ValueError):
    """The flags file cannot be trusted. The message names the file and the key, never more of its text."""


class Flags:
    """The effective flags of one process: values by name, and where each came from."""

    def __init__(self, values, sources):
        self.values, self.sources = values, sources

    def __getitem__(self, name):
        return self.values[name]


def _document(path):
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise FlagsError(f"{FILE} at {path} is unreadable ({type(exc).__name__}); the process will not boot") from None
    try:
        document = json.loads(text)
    except ValueError:
        raise FlagsError(f"{FILE} at {path} is not valid JSON") from None
    if not isinstance(document, dict):
        raise FlagsError(f"{FILE} at {path} must be a JSON object of flag names to true or false")
    return document


def load(path, keys, environ=None, defaults=None):
    """-> Flags for the file at `path` and the names in `keys` ({name: test-override env var}). `defaults` ({name: bool}) is what a name
    absent from the file gets; none given, every such flag is off. Order: file true, env 1, file false, default."""
    environ = os.environ if environ is None else environ
    document = _document(path)
    for name, value in document.items():
        if name not in keys:
            raise FlagsError(f"{FILE} at {path} has the unknown flag {name!r}; it takes {sorted(keys)}")
        if not isinstance(value, bool):
            raise FlagsError(f"{FILE} at {path}: {name} must be true or false")
    values, sources = {}, {}
    for name, env_name in keys.items():
        if document.get(name):
            values[name], sources[name] = True, "file"
        elif environ.get(env_name) == "1":
            values[name], sources[name] = True, "env"
        elif name in document:
            values[name], sources[name] = False, "file"
        else:
            values[name], sources[name] = bool((defaults or {}).get(name)), "default"
    return Flags(values, sources)


def describe(who, flags):
    """The boot line: `flags (who): name=on(file) name=off(default) ...`."""
    return f"flags ({who}): " + " ".join(f"{name}={'on' if flags[name] else 'off'}({flags.sources[name]})" for name in flags.values)
