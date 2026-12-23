"""api_keys.py v1.1: product-wide provider keys in the current user's Credential Manager.

Settings receives presence and write time only. for_spawn is the sole value-returning
entry point, reserved for vendor launch wiring; no room tool exposes this module.
"""
from datetime import datetime, timezone
import threading


TARGETS = {"claude": "TSaR/anthropic_api_key", "codex": "TSaR/openai_api_key"}
MAX_BYTES = 2560
MAX_CHARS = MAX_BYTES // 2
NOT_FOUND = 1168
_LOCK = threading.RLock()


class KeyStoreError(ValueError):
    """A fixed explanation that contains no credential or native exception text."""


def vendor_ok(vendor):
    if not isinstance(vendor, str) or vendor not in TARGETS:
        raise KeyStoreError("vendor must be claude or codex")
    return vendor


def _key_text(value):
    if (not isinstance(value, str) or not value
            or not value.isascii() or any(c.isspace() or not c.isprintable() for c in value)):
        raise KeyStoreError("key must contain printable ASCII characters without whitespace")
    if len(value) > MAX_CHARS:
        raise KeyStoreError("key exceeds Windows Credential Manager's 2560-byte limit (1280 ASCII characters)")
    return value


class KeyStore:
    def __init__(self, driver=None):
        self._driver_override = driver

    def _driver(self):
        if self._driver_override is not None:
            return self._driver_override
        try:
            import win32cred
        except ImportError:
            raise KeyStoreError("Windows Credential Manager is unavailable") from None
        return win32cred

    def _read(self, vendor):
        target = TARGETS[vendor_ok(vendor)]
        try:
            row = self._driver().CredRead(target, 1, 0)  # CRED_TYPE_GENERIC
        except KeyStoreError:
            raise
        except Exception as exc:
            if getattr(exc, "winerror", None) == NOT_FOUND:
                return None
            raise KeyStoreError("Windows Credential Manager could not read the key") from None
        if not isinstance(row, dict) or not isinstance(row.get("CredentialBlob"), bytes):
            raise KeyStoreError("the stored key is invalid")
        try:
            _key_text(row["CredentialBlob"].decode("utf-16-le"))
        except (UnicodeError, KeyStoreError):
            raise KeyStoreError("the stored key is invalid") from None
        return row

    @staticmethod
    def _view(vendor, row):
        stamp = row.get("LastWritten") if row is not None else None
        if isinstance(stamp, datetime):
            stamp = stamp.astimezone(timezone.utc).isoformat()
        else:
            stamp = None
        return {"vendor": vendor, "key_set": row is not None, "updated_at": stamp, "max_chars": MAX_CHARS}

    def status(self, vendor):
        return self._view(vendor_ok(vendor), self._read(vendor))

    def is_set(self, vendor):
        return self._read(vendor) is not None

    def set_key(self, vendor, value):
        target, text = TARGETS[vendor_ok(vendor)], _key_text(value)
        with _LOCK:
            try:
                self._driver().CredWrite({"Type": 1, "TargetName": target, "CredentialBlob": text,
                                          "Persist": 2, "UserName": "TSaR"}, 0)  # LOCAL_MACHINE: current user across logins
            except KeyStoreError:
                raise
            except Exception:
                raise KeyStoreError("Windows Credential Manager could not store the key") from None
            row = self._read(vendor)
            if row is None or row["CredentialBlob"] != text.encode("utf-16-le"):
                raise KeyStoreError("the stored key did not match the requested change")
            return self._view(vendor, row)

    def clear_key(self, vendor):
        target = TARGETS[vendor_ok(vendor)]
        with _LOCK:
            try:
                self._driver().CredDelete(target, 1, 0)
            except KeyStoreError:
                raise
            except Exception as exc:
                if getattr(exc, "winerror", None) != NOT_FOUND:
                    raise KeyStoreError("Windows Credential Manager could not clear the key") from None
            if self._read(vendor) is not None:
                raise KeyStoreError("the key clear could not be confirmed")
            return self._view(vendor, None)

    def for_spawn(self, vendor):
        """Launch wiring only: missing/unreadable API credentials fail the launch, never switch its bill."""
        row = self._read(vendor)
        if row is None:
            raise KeyStoreError("API mode needs a stored key; set a key or choose subscription mode")
        return row["CredentialBlob"].decode("utf-16-le")
