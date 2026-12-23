"""auth_mode.py v1.1: per-room billing mode with a validated writer and stored-value echo.

The cockpit will be the only writer. This backend ships with launch wiring; no
visible toggle or room tool exists until that wiring is released with it.
"""
from pathlib import Path
import threading

from . import api_keys, jsonstore


DEFAULTS = {"claude": "sub", "codex": "sub"}
MODES = ("sub", "api")
CLAUDE_KEY_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")     # a Claude API launch's child env carries neither
CODEX_KEY_ENV = ("OPENAI_API_KEY", "CODEX_API_KEY")                  # nor a Codex one: the app-server ignores them, and a chair must not inherit one
KEY_ENV = {"claude": CLAUDE_KEY_ENV, "codex": CODEX_KEY_ENV}
# A vendor whose API mode cannot work: the writer refuses it by name, a stored one is refused at launch, and the cockpit draws it as
# unavailable (P54-46). Empty since P54-47: a Codex API launch logs in over the app-server's stdin into an in-memory store (codex.py).
UNAVAILABLE = {}
_LOCK = threading.RLock()


class ModeError(ValueError):
    pass


def _fields(body, expected, where):
    if not isinstance(body, dict):
        raise ModeError(f"{where} must be a JSON object")
    unknown, missing = set(body) - expected, expected - set(body)
    if unknown:
        raise ModeError(f"{where} has unknown key {sorted(unknown)[0]!r}")
    if missing:
        raise ModeError(f"{where} is missing {sorted(missing)[0]!r}")


class ModeStore:
    def __init__(self, path=None, keys=None):
        if path is None:
            from . import config
            path = config.STATE / "auth_mode.json"
        self.path = Path(path)
        self.keys = keys if keys is not None else api_keys.KeyStore()

    def load(self):
        try:
            values = jsonstore.load(self.path, strict=True)
        except FileNotFoundError:
            return dict(DEFAULTS)
        except (OSError, ValueError):
            raise ModeError("the auth mode file could not be read") from None
        _fields(values, set(DEFAULTS), "auth mode file")
        for vendor, value in values.items():
            if not isinstance(value, str) or value not in MODES:
                raise ModeError(f"auth mode file: {vendor} must be sub or api")
        return values

    def save(self, body):
        _fields(body, {"vendor", "auth_mode"}, "request")
        vendor, mode = body["vendor"], body["auth_mode"]
        if not isinstance(vendor, str) or vendor not in DEFAULTS:
            raise ModeError("vendor must be claude or codex")
        if not isinstance(mode, str) or mode not in MODES:
            raise ModeError("auth_mode must be sub or api")
        with _LOCK:
            if mode == "api" and vendor in UNAVAILABLE:
                raise ModeError(UNAVAILABLE[vendor])
            if mode == "api":
                self._require_key(vendor)
            values = self.load()
            values[vendor] = mode
            try:
                jsonstore.write_atomic(self.path, values)
            except OSError:
                raise ModeError("the auth mode file could not be written") from None
            stored = self.load()
            if stored != values or not self.path.is_file():
                raise ModeError("the auth mode change could not be confirmed")
            return {"vendor": vendor, "auth_mode": stored[vendor]}

    def for_launch(self, vendor, base_env, *, unsupported=None, key_control=None):
        """Snapshot the selected bill and child env. The env is launch-only, never an echo or a file.

        Subscription preserves the existing environment. Unsupported API paths refuse
        before reading a credential; a missing API key never falls back to subscription.

        A Claude API launch carries NO key in its env: Claude Code asks a human to approve an ANTHROPIC_API_KEY it finds there,
        so the key reaches the chair through the apiKeyHelper spawn writes (room/key_helper.py). This still asks the store whether
        the key is set, so a missing key refuses the spawn here and can never fall through to a subscription login. A red control
        (key_control="red") uses a fixed fake helper value and never touches the store.
        """
        api_keys.vendor_ok(vendor)
        mode = self.load()[vendor]
        if mode == "api" and unsupported:
            raise ModeError(f"API mode is not supported on {unsupported}; choose subscription mode or a supported launch")
        if mode == "api" and vendor in UNAVAILABLE:         # a stored choice from before the writer refused it: no key read, no launch
            raise ModeError(UNAVAILABLE[vendor])
        if key_control is not None and (key_control != "red" or mode != "api"):
            raise ModeError(f"key_control must be \"red\" and only in api mode, got {key_control!r} in {mode} mode")
        env = dict(base_env)
        if mode != "api":
            return mode, env
        carried = [name for name in KEY_ENV[vendor] if name in env]
        if carried:                # a key the chair would inherit past the helper: refused by name, the value is never read or printed
            raise ModeError(f"the launch environment already carries {carried[0]}; the room serves an API key itself, never through the environment")
        if key_control is None:
            self._require_key(vendor)
        return mode, env

    def _require_key(self, vendor):
        """The one presence preflight (the writer and a launch): an unreadable store or a missing key refuses, key-free."""
        try:
            present = self.keys.is_set(vendor)
        except api_keys.KeyStoreError:
            raise ModeError("the API key store is unavailable") from None
        if not present:
            raise ModeError("API mode needs a stored key; set a key or choose subscription mode")
