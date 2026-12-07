"""The canon MCP's session store (orch#53, P21-35 S2a): who owns a session, and the state a session keeps.

A session has two values minted at `initialize`. The `sid` is a nonsecret label, the key of the public state file and what
a client echoes as Mcp-Session-Id; knowing it grants nothing. The credential is a random secret returned once to the
initializing connection; only its sha256 is kept, in a SEPARATE file under the switchboard's secret folder (a folder the
fence in resolve.secret_roots covers), so serving the state file leaks no ownership. Ownership is `verify(sid, credential)`.

Mint order is state record first, then verifier, then the caller returns the credential: a returned credential always has both
files behind it. A state record with no verifier, or the reverse, is an unknown session after a restart. A file that is
corrupt or unreadable raises StoreError on every call; it is never replaced by an empty store. One writer (the switchboard
process), a lock, write-temp-then-rename. The request's verified session travels in CURRENT, set per call and reset in a
`finally`, never in a module global.
"""
import contextvars
import copy
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

from . import attest

TTL = 30 * 24 * 3600                       # a session unseen this long is gone, as in the librarian's store
PERSIST_EVERY = 60                         # stamps reach disk at most this often: a crash loses at most this much anchor state;
                                           # a write that FAILS raises StoreError and fails the tool call, it is never swallowed
CURRENT = contextvars.ContextVar("canon_session", default=None)


class StoreError(RuntimeError):
    pass


def _read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise StoreError(f"{path.name} is not readable ({type(exc).__name__}); not replaced with an empty store") from exc
    if not isinstance(data, dict):
        raise StoreError(f"{path.name} is not a JSON object; not replaced with an empty store")
    return data


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def _digest(credential):
    return hashlib.sha256(credential.encode()).hexdigest()


class SessionStore:
    def __init__(self, state_path, verifier_path, clock=time.time):
        self.state_path, self.verifier_path, self.clock = Path(state_path), Path(verifier_path), clock
        self.lock = threading.Lock()
        self.state = self.verifiers = None
        self.saved = 0.0

    def _load(self):
        if self.state is None:
            self.state, self.verifiers = _read(self.state_path), _read(self.verifier_path)

    def _live(self, sid):
        record = self.state.get(sid)
        return record is not None and sid in self.verifiers and record["last_seen"] + TTL > self.clock()

    def mint(self, instance="unknown"):
        """-> (sid, credential) with the state record and the verifier already on disk. Raises StoreError or OSError and mints nothing.
        `instance` is the client's self-reported name: an untrusted display label, never identity or authority."""
        with self.lock:
            self._load()
            now = self.clock()
            keep = [sid for sid in self.state if self._live(sid)]
            sid, credential = secrets.token_urlsafe(16), secrets.token_urlsafe(32)
            state = {**{k: self.state[k] for k in keep}, sid: {"created": now, "last_seen": now, "last_tool": None, "instance": instance,
                                                                       "project": None, "seen": {}, "set": None, "anchors": 0}}
            verifiers = {**{k: self.verifiers[k] for k in keep}, sid: _digest(credential)}
            _write(self.state_path, state)
            _write(self.verifier_path, verifiers)
            self.state, self.verifiers, self.saved = state, verifiers, now
            return sid, credential

    def check(self, sid, credential):
        """-> "unknown" (no live session by that sid: the client re-initializes), "none" (known, no credential), "bad" or "ok"."""
        with self.lock:
            self._load()
            if not self._live(sid):
                return "unknown"
            if not credential:
                return "none"
            return "ok" if hmac.compare_digest(self.verifiers[sid], _digest(credential)) else "bad"

    def proof_key(self, sid):
        """G81 Track D: the key this live session's proof is made with (attest.CANON_SESSION): its stored verifier, which is the
        sha256 of the credential. None when there is no live session by that sid. No stamp, no write."""
        with self.lock:
            self._load()
            return attest.ProofKey.of_verifier(self.verifiers[sid]) if isinstance(sid, str) and self._live(sid) else None

    def update(self, sid, change):
        """Apply `change(record)` to a detached deep copy of the session's record, save the state file, and only then swap the copy
        in; the lock covers all of it. A failed save raises StoreError and leaves the stored record as it was. -> change's result."""
        with self.lock:
            self._load()
            if not self._live(sid):
                raise StoreError("the session is unknown or expired")
            record = copy.deepcopy(self.state[sid])
            result = change(record)
            record["last_seen"] = now = self.clock()
            state = {**self.state, sid: record}
            try:
                _write(self.state_path, state)
            except OSError as exc:
                raise StoreError(f"the session store could not save {self.state_path.name}: {type(exc).__name__}") from exc
            self.state, self.saved = state, now
            return result

    def get(self, sid):
        """A detached deep copy of the session's record, or None when it is unknown or expired."""
        with self.lock:
            self._load()
            return copy.deepcopy(self.state[sid]) if self._live(sid) else None

    def stamp(self, tool):
        """The canon_serve.STAMP seam: records the tool on the VERIFIED session of this call, and nothing without one."""
        sid = CURRENT.get()
        if sid is None:
            return
        with self.lock:
            now = self.clock()
            self.state[sid].update(last_seen=now, last_tool=tool)
            if now - self.saved >= PERSIST_EVERY:
                try:
                    _write(self.state_path, self.state)
                except OSError as exc:
                    raise StoreError(f"the session store could not save {self.state_path.name}: {type(exc).__name__}") from exc
                self.saved = now
