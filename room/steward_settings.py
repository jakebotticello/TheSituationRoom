"""The Steward's two settings (P23-7 / orch#66, owner 545688): one non-secret file every room reads and only the switchboard writes.

    %LOCALAPPDATA%\\TSaR\\steward\\settings.json     exactly {"checkin_min": int, "grace_min": int}

    settings_path()        -> the file's Path
    load(path=None)        -> Settings(values, source)     read fresh on every call, no cache
    validate(body)         -> {checkin_min, grace_min}     the writer's check: exactly both keys, whole minutes in BOUNDS
    save(body, path=None)  -> Settings                     the switchboard's one write; the answer is load() of what landed

checkin_min is how often the steward room checks in on its own; grace_min is how long a room may sit with a required seat empty
before it wakes the Steward. An absent file is the owner's defaults, source "default". Anything else that isn't exactly the two keys in
bounds raises SettingsError naming the file and the key, never more of its text: a bad file is said, never read as the defaults.
"""
import json
import pathlib

from . import jsonstore, resolve

FILE = "settings.json"
DEFAULTS = {"checkin_min": 30, "grace_min": 10}
BOUNDS = {"checkin_min": (5, 240), "grace_min": (1, 60)}


class SettingsError(ValueError):
    """The settings can't be trusted. The message names the file or the key, never more of the file's text."""


class Settings:
    """The effective settings: values {checkin_min, grace_min} and where they came from, "file" or "default"."""

    def __init__(self, values, source):
        self.values, self.source = values, source

    def as_dict(self):
        return {**self.values, "source": self.source}


def settings_path():
    return resolve.steward_dir() / FILE


def validate(body, where="the settings"):
    """-> {checkin_min, grace_min}, or SettingsError naming the key. `where` names the file or the request in the message."""
    if not isinstance(body, dict):
        raise SettingsError(f"{where} must be a JSON object of {sorted(DEFAULTS)}")
    unknown, missing = set(body) - set(DEFAULTS), set(DEFAULTS) - set(body)
    if unknown:
        raise SettingsError(f"{where} has the unknown key {sorted(unknown)[0]!r}; it takes {sorted(DEFAULTS)}")
    if missing:
        raise SettingsError(f"{where} is missing {sorted(missing)[0]!r}; it takes {sorted(DEFAULTS)}")
    for key, (low, high) in BOUNDS.items():
        value = body[key]
        if type(value) is not int or not low <= value <= high:
            raise SettingsError(f"{where}: {key} must be a whole number of minutes from {low} to {high}")
    return {key: body[key] for key in DEFAULTS}


def load(path=None):
    """-> Settings. No file is the defaults; an unreadable, unparseable or invalid one raises SettingsError."""
    file = pathlib.Path(path or settings_path())
    try:
        text = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Settings(dict(DEFAULTS), "default")
    except (OSError, UnicodeDecodeError) as exc:
        raise SettingsError(f"{FILE} at {file} is unreadable ({type(exc).__name__})") from None
    try:
        document = json.loads(text)
    except ValueError:
        raise SettingsError(f"{FILE} at {file} is not valid JSON") from None
    return Settings(validate(document, f"{FILE} at {file}"), "file")


def save(body, path=None):
    """The switchboard's one write: validate, replace the file atomically, and answer with what reads back."""
    values = validate(body, "the request")
    file = pathlib.Path(path or settings_path())
    jsonstore.write_atomic(file, values)
    return load(file)
