"""api_auth.py v1.0: cockpit-only key and billing controls; replies contain state words, never a key."""
from . import api_keys, auth_mode


ACTIONS = {
    "set_key": {"action", "vendor", "key"},
    "clear_key": {"action", "vendor"},
    "set_mode": {"action", "vendor", "auth_mode"},
}


class Settings:
    def __init__(self, keys=None, modes=None):
        self.keys = keys if keys is not None else api_keys.KeyStore()
        self.modes = modes if modes is not None else auth_mode.ModeStore(keys=self.keys)

    def _row(self, status, modes):
        """One vendor's row: the key state, the stored choice, and why API billing cannot be chosen (None when it can)."""
        return {**status, "auth_mode": modes[status["vendor"]], "api_unavailable": auth_mode.UNAVAILABLE.get(status["vendor"])}

    def get(self):
        modes = self.modes.load()
        return {"vendors": [self._row(self.keys.status(vendor), modes) for vendor in api_keys.TARGETS]}

    def post(self, body):
        if not isinstance(body, dict):
            raise auth_mode.ModeError("request must be a JSON object")
        action = body.get("action")
        if not isinstance(action, str) or action not in ACTIONS:
            raise auth_mode.ModeError("action must be set_key, clear_key or set_mode")
        auth_mode._fields(body, ACTIONS[action], "request")
        vendor = api_keys.vendor_ok(body["vendor"])
        if action == "set_mode":
            self.modes.save({"vendor": vendor, "auth_mode": body["auth_mode"]})
            result = self.keys.status(vendor)
        elif action == "set_key":
            result = self.keys.set_key(vendor, body["key"])
        else:
            result = self.keys.clear_key(vendor)
        return self._row(result, self.modes.load())
