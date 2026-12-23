"""Guests (oc#202, canon/build-specs/contracts/guest_contract.md): outside desktop apps that talk to the room, message only.

    Guests(store, log, relay_names=None, directory=None)
    .add(name, by="jake")  the owner's cockpit call, or an OC's `guest` tool (`by` is who, in the event). Mints the token, writes it to
                           state\\guests\\<name>.token and says nothing of it: -> {"name", "fingerprint", "added"}. A refused name
                           raises GuestError and names why.
    .invite(name)          the join prompt the owner copies from the cockpit: -> {"name", "prompt"}. A read: it names the room, the guest and
                           the /boot project, and writes nothing. A name that is not a live guest raises GuestError
    .claim(name, wake=None)  the join call's check: a live, non-revoked guest, -> {"name"} (+ "wake": how the join armed the
                           guest's wake), or GuestError (one text for every refusal). Repeatable: a rejoin is the reconnect
    .connector(name)       the app-config entry: no token in it. An installed room names the published launcher (<app>\\guest_stdio.py, name)
                           and no release folder; only a source checkout names `-m room.guest` with PYTHONPATH=<repo>
    .connector_entry(name) a live guest's entry again: a read, nothing minted, rotated, stored or logged (for a re-paste)
    .revoke(name, by="jake", keep_name=False)  the token file goes, the next call is refused; keep_name is an UNSEAT (P46-38), a
                           plain revoke is the permanent burn, an unseated row's included
    .reseat(name, by="jake")  an unseated guest, same name, a new token (a plain revoked one is never reseated)
    .verify(name, token)   the guest's own credential path (never a chair token). -> the name, or GuestError
    .names()               the names that are guests now, revoked and unseated ones included (a revoked name is never reused; an
                           unseated name is only reseated)
    .unread(name)          mail whose stored `to` names the guest, from its registration, never read before. Never `room`,
                           never a role: directed mail only (contract §2)
    .rows()                the cockpit's list: name, unread, last_seen, revoked, unseated, wake, wake_failing
    .set_wake(name, kind, thread=None, by, session=None)   how the room nudges the guest (oc#227, orch#106): codex_queue |
                           claude_remote | self_armed | none
    .wake_pass()           the poller: one nudge per batch of unread mail, for codex_queue and claude_remote guests only

The registry (state\\guests\\guests.json) holds a token's sha256, never the token. `last_seen` is in memory, so a restart
shows none until the guest's next call (contract §4: no presence claim).
"""
import functools
import hashlib
import hmac
import math
import os
import pathlib
import re
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

from . import attest, bridge, canon_serve, claude_knock, config, db, jsonstore, projections, registry, roomconfig

DIR = config.STATE / "guests"
NAME_RE = re.compile(r"[a-z][a-z0-9]{1,15}")
INSTALLED_MARKER = "INSTALLED_REF"       # room.install's marker (install.MARKER; a test pins the pair): its presence is what "installed" means here
LAUNCHER = "guest_stdio.py"              # the stable launcher room.install publishes beside current.txt (install.GUEST_LAUNCHER)
# A guest's wake (oc#227). codex_queue: the room queues a fixed line on the app's Codex thread. claude_remote (orch#106): the
# room's helper knocks a Claude Code session's Remote Control with one fixed line. self_armed: the app re-arms its own turns
# and the room never pushes: the default for every guest that is neither. none: nothing.
# The join prompt names no secret: a guest joins with the room and its own name, and the room checks the name is a live guest.
# P40-2: a Codex guest arms its own wake by passing its own thread id to join, which it can state when asked. The room arms codex_queue for
# any lowercase UUID, with no session-file check: a new app thread can have no rollout (P54-22). No lookup or guess here.
CODEX_THREAD = (" If you are a Codex app session, also pass `thread`: your own Codex thread id, a lowercase UUID; if you cannot tell what "
                "it is, join without it.")
PROMPT = ("Run /boot {tag}, then join TSaR as guest `{name}` in room `{room}`: call the tsar `join` tool with room \"{room}\" "
          "and guest \"{name}\"." + CODEX_THREAD)
WAKE_KINDS = ("codex_queue", "claude_remote", "self_armed", "none")
PUSHED_KINDS = ("codex_queue", "claude_remote")          # the wakes the room sends; the other two it never pushes
THREAD_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
WAKE_POLL_S, WAKE_QUIET_S, WAKE_RETRY_S, WAKE_TRIES, QUEUE_TIMEOUT_S, KNOCK_TIMEOUT_S = 5.0, 120, 60, 3, 15, 20
# A nudge sits in the app's queue until its thread next runs: 5 and 8.3 min seen (room:742418, builder-attributed), a 9.5 min gap in
# one sample. Past this age an unread knock is presumed lost and may be sent again. A Codex queue entry stacks instead (orch#467:
# the app caps a thread's queue at 100), so it goes again only after activity is observed on the thread; WAKE_STALL_S without it
# tells OC. A thread with no rollout has no activity to observe, so it goes again on this age alone (P54-22).
WAKE_REARM_S, WAKE_STALL_S = 900, 3600
# What `codex queue` says when the thread already holds 100 submissions (measured: cxanalyst, room:960836 and 5 later episodes).
# Any other failure text keeps the three-try path.
QUEUE_CAP_TEXT = "queue cannot contain more than 100 submissions"
# A join's `wake` (check_wake): kind -> the keys it takes besides kind. WHY_MAX bounds the switchboard's own reason text.
JOIN_WAKES = {"self_armed": (), "none": (), "claude_remote": ("session", "pid", "proc_start"), "codex_queue": ("thread",),
              "unarmed": ("why",)}
WHY_MAX = 200
WAKE_TEXT = "Room mail is waiting for guest {name}. Call the room inbox tool now."
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)     # the daemon runs hidden: a console child would flash a window
# Never a guest: the words the address grammar already gives a meaning.
NOT_GUESTS = frozenset({"huddle", "all", roomconfig.STEWARD_LABEL.lower(), *(r.lower() for r in roomconfig.ROLES), *(a.lower() for a in roomconfig.ROLE_ALIASES)})


class GuestError(ValueError):
    """A guest request the room refuses. The message is what the owner or the connector reads."""


def boot_tag():
    """The group `/boot` takes for this room: the product's canon group (canon_serve._group, the lookup the tsar boot tool makes)
    whose root is the room's project folder. No root match and no canon foundation configured, or a match with no boot_doc, is a
    room with no project: `universal`. A group list that will not read, two groups on one root, a boot_doc whose file is missing,
    or a room with a canon foundation and no rooted group is a GuestError, never `universal`."""
    try:
        groups = canon_serve._groups()
    except (OSError, ValueError) as e:                  # a missing file is OSError, a bad one ValueError (JSON)
        raise GuestError(f"the canon group list will not read ({e}); the join prompt cannot name a /boot project") from e
    rooted = []
    for key, group in groups.items():
        try:
            if registry.same_path(str(group["root"]), str(config.PROJECT_DIR)):          # same_path takes text, not a Path
                rooted.append(key)
        except registry.RegistryError:                  # another group's odd root is not this room's problem
            continue
    if len(rooted) > 1:
        raise GuestError(f"canon groups {sorted(rooted)} share {config.PROJECT_DIR}; the join prompt cannot choose a /boot project")
    if not rooted:
        if config.CANON_SOURCES[config.PROJECT]["foundation"]:
            raise GuestError(f"no canon group is rooted at {config.PROJECT_DIR}; map one so the join prompt can name a /boot project")
        return canon_serve.UNIVERSAL
    group = groups[rooted[0]]
    if not group.get("boot_doc"):
        return canon_serve.UNIVERSAL
    if not (pathlib.Path(group["root"]) / group["boot_doc"]).is_file():
        raise GuestError(f"canon group {rooted[0]} names {group['boot_doc']}, which is not a file; the join prompt cannot name a /boot project")
    return rooted[0]


def _sha(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def to_of(ev):
    to = ev.get("to") or []
    return [to] if isinstance(to, str) else to


class Guests:
    def __init__(self, store, log, relay_names=None, directory=None, run=None, clock=time.time, sessions=None,
                 transcripts=None):
        """`relay_names`: () -> the relay addresses visible now (declared instances and relay senders). A name on it is
        refused at registration; it is a partial list, and the contract says so rather than claiming prevention.
        `run`, `clock`, `sessions` (the Codex sessions folder) and `transcripts` (Claude Code's projects folder) are the
        wake's seams, for tests."""
        self.store, self.log = store, log
        self.relay_names = relay_names or (lambda: ())
        self.dir = directory or DIR
        self.path = self.dir / "guests.json"
        self.run, self.clock = run or subprocess.run, clock
        self.sessions = sessions or pathlib.Path(os.environ.get("CODEX_HOME") or pathlib.Path.home() / ".codex") / "sessions"
        self.transcripts = transcripts or pathlib.Path.home() / ".claude" / "projects"
        self._tries = {}                 # guest -> {"n": failed nudges for this batch, "next": earliest retry}; memory only
        self.last_seen = {}
        self._lock = threading.Lock()            # add and revoke are each one step: check, token file, row, event

    def _rows(self, strict=False):
        """The registry. Strict (add's own read): a corrupt or unreadable file is a GuestError, never read as empty, so the
        next write cannot overwrite every other guest's row. A missing file is no guests yet."""
        try:
            return jsonstore.load(self.path, strict=strict)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            raise GuestError(f"the guest registry {self.path.name} will not read ({e}); repair or move it aside") from e

    def names(self, strict=False):
        return frozenset(self._rows(strict=strict))

    def live(self, name):
        row = self._rows().get(name)
        return bool(row) and not row.get("revoked_at")

    @staticmethod
    def arc_of(name):
        """The arc a guest's reads and writes are scoped to (oc#229): the room's own today, one seam when a guest is scoped
        elsewhere."""
        return config.ROOM_ARC

    def refuse_name(self, name):
        """Why `name` may not be a guest, or None."""
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            return "a guest name is 2-16 lowercase letters and digits, starting with a letter"
        cfg = roomconfig.current()
        if name in cfg.chairs or any(roomconfig.id_label(c) == name for c in cfg.chairs):
            return f"{name} is a seat"
        if name in NOT_GUESTS or name in roomconfig.RESERVED:
            return f"{name} is a reserved word"
        row = self._rows().get(name)
        if row:
            return (f"{name} is an unseated guest (reseat it: seat op restore)" if row.get("unseated")
                    else f"{name} is already a guest (a revoked name is never reused)")
        if name in set(self.relay_names()):
            return f"{name} is a relay address"
        return None

    @staticmethod
    def connector(name):
        """The entry an app's MCP config takes for this guest. ROOM_ID names this room (oc#289 12c), so the connector finds its port and
        token folder in the registry and never defaults to another room. The token is not in it: the connector reads it from
        state\\guests.
        An INSTALLED room (its folder carries INSTALLED_REF) names the stable launcher room.install publishes beside current.txt, which
        follows the selected release, so the entry pins no release folder (P23-270). It never falls back to the old `-m room.guest` +
        PYTHONPATH form: a missing launcher, or an unreadable marker, is a GuestError that says so, because that form pins a release a
        reclaim can remove. Only a source checkout (no marker) names the repo itself, which runs from any working directory."""
        try:
            (config.REPO / INSTALLED_MARKER).stat()
        except FileNotFoundError:
            return {"command": sys.executable, "args": ["-m", "room.guest", name],
                    "env": {"PYTHONPATH": str(config.REPO), "ROOM_ID": config.PROJECT}}
        except OSError as e:
            raise GuestError(f"no connector entry was built: this install's {INSTALLED_MARKER} cannot be read ({type(e).__name__})") from None
        launcher = config.REPO.parent / LAUNCHER
        if not launcher.is_file():
            raise GuestError(f"no connector entry was built: this install has no published guest launcher at {launcher}; "
                             "install a release that ships it (python -m room.install), then ask again")
        return {"command": sys.executable, "args": [str(launcher), name], "env": {"ROOM_ID": config.PROJECT}}

    def connector_entry(self, name):
        """A live guest's connector entry again, for a re-paste: -> {"name", "connector"}. A read, like invite: nothing is minted, rotated,
        stored or logged, and the token is not in it. A name that is not a live guest raises GuestError."""
        row = self._rows(strict=True).get(name) if isinstance(name, str) else None
        if not row or row.get("revoked_at"):
            raise GuestError(f"{name!r} is not a live guest")
        return {"name": name, "connector": self.connector(name)}

    def add(self, name, by="jake"):
        with self._lock:
            self._rows(strict=True)
            why = self.refuse_name(name)
            if why:
                raise GuestError(f"guest not added: {why}")
            token = secrets.token_urlsafe(32)
            self.dir.mkdir(parents=True, exist_ok=True)
            epoch = int(time.time())
            (self.dir / f"{name}.token").write_text(token, encoding="utf-8")    # before the registry row: no row without a token
            jsonstore.update(self.path, lambda t: t.update({name: {"sha256": _sha(token), "epoch": epoch, "revoked_at": None}}))
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC,
                      body=f"guest {name} added", meta={"event": "guest_added", "guest": name, "by": by,
                                                        "fingerprint": _sha(token)[:16]})
            return {"name": name, "fingerprint": _sha(token)[:16], "added": epoch}

    def invite(self, name):
        """The join prompt for a live guest: a read, with nothing minted, stored or logged. The /boot project is boot_tag()'s,
        and its error is the answer when the room cannot name one."""
        row = self._rows(strict=True).get(name) if isinstance(name, str) else None
        if not row or row.get("revoked_at"):
            raise GuestError(f"{name!r} is not a live guest")
        return {"name": name, "prompt": PROMPT.format(tag=boot_tag(), name=name, room=config.PROJECT)}

    @staticmethod
    def check_wake(wake):
        """The shape of a join's `wake`, refused by name before the guest is looked up. Exactly:
        {kind: self_armed | none}, {kind: claude_remote, session: UUID, pid: int, proc_start: int} (the switchboard derived them from
        the join's connection), {kind: codex_queue, thread: UUID} (a Codex ancestor, and the thread id the guest passed) or
        {kind: unarmed, why: str} (it found nothing to derive)."""
        if not isinstance(wake, dict) or not isinstance(wake.get("kind"), str) or wake["kind"] not in JOIN_WAKES:
            raise GuestError(f"wake must be an object whose kind is one of {list(JOIN_WAKES)}")
        kind, want = wake["kind"], JOIN_WAKES[wake["kind"]]
        if set(wake) != {"kind", *want}:
            raise GuestError(f"wake kind {kind} takes exactly {sorted(want)} besides kind, got {sorted(set(wake) - {'kind'})}")
        for key in ("session", "thread"):
            if key in want and not (isinstance(wake[key], str) and THREAD_RE.fullmatch(wake[key])):
                raise GuestError(f"wake {key} must be a lowercase UUID")
        for key in ("pid", "proc_start"):
            if key in want and not (type(wake[key]) is int and wake[key] > 0):
                raise GuestError(f"wake {key} must be a positive integer")
        if "why" in want and not (isinstance(wake["why"], str) and 0 < len(wake["why"]) <= WHY_MAX):
            raise GuestError(f"wake why must be 1-{WHY_MAX} characters")

    def _arm(self, name, wake):
        """The join's wake, after the guest checked live: -> {"armed", "kind", "reason", "effective"} where `effective` is the wake row now in
        force. A wake that cannot be armed leaves the existing row as it was, records `guest_wake_unarmed`, tells OC and never fails
        the join. An opt-out sets the row. An armed codex_queue join whose thread has no readable rollout also answers
        `no_rollout`, which the join reply warns on."""
        kind, why = wake["kind"], None
        try:
            if kind == "claude_remote":
                code = claude_knock.check(wake["session"], wake["pid"], wake["proc_start"])
                why = None if code is None else claude_knock.REASONS[code]
                if why is None:
                    self.set_wake(name, kind, by="join", session=wake["session"],
                                  extra={"source": "join", "pid": wake["pid"], "proc_start": wake["proc_start"]})
            elif kind == "codex_queue":     # the guest named the thread; a thread `codex queue` cannot reach fails loud in wake_pass
                self.set_wake(name, kind, thread=wake["thread"], by="join", extra={"source": "join"})
            elif kind == "unarmed":
                why = wake["why"]
            else:
                self.set_wake(name, kind, by="join")
        except (GuestError, OSError) as e:
            why = f"the wake could not be saved ({e})"
        effective = (self._rows().get(name) or {}).get("wake") or {"kind": "self_armed"}
        if why is not None:
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC,
                      body=f"guest {name}: wake not armed at join: {why}",
                      meta={"event": "guest_wake_unarmed", "guest": name, "why": why})
            self._tell_oc(f"guest {name} joined but its wake was not armed: {why}. Its wake stays {effective['kind']}.")
        out = {"armed": why is None and kind in ("claude_remote", "codex_queue"), "kind": kind, "reason": why, "effective": effective}
        if kind == "codex_queue" and out["armed"] and self._written(wake) is None:
            out["no_rollout"] = True        # `codex queue` reads only local threads (P54-23)
        return out

    def claim(self, name, wake=None):
        """The join call: a live, non-revoked guest is claimed. Every refusal (no such guest, revoked) is the one text, so the
        answer never says which names exist. Nothing is spent, so a rejoin after a drop is the same call. A `wake` (check_wake) is
        shape-checked first, then armed: -> {"name", "wake": _arm's answer}. The session and pid in it are the caller's assertion,
        re-checked here against the registry and the live process, not attestation of who called."""
        if wake is not None:
            self.check_wake(wake)
        with self._lock:
            row = self._rows().get(name) if isinstance(name, str) else None
            if not row or row.get("revoked_at"):
                raise GuestError("join refused")
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC,
                      body=f"guest {name} joined", meta={"event": "guest_claimed", "guest": name})
            return {"name": name} if wake is None else {"name": name, "wake": self._arm(name, wake)}

    def view(self):
        """The Steward's read of this room's guests (steward_export, read kind guests): one row per guest, from a strict registry read.
        -> [{name, revoked, unseated (a revoked guest whose name a reseat can still seat), wake (the kind only: never a thread or session), joined (a guest_claimed event exists), added_by (the newest
        guest_added event's `by`, steward:<receipt id> for a Steward add), unarmed_why (the newest guest_wake_unarmed reason, only while no
        later wake was set)}]. Raises GuestError when the registry will not read: a caller reads that as unknown, never as no guests."""
        rows = self._rows(strict=True)

        def newest(kind):
            latest = {}
            for e in self.store.bucket(("event", kind)):
                guest = (e.get("meta") or {}).get("guest")
                if guest not in latest or (e.get("seq") or 0) >= (latest[guest].get("seq") or 0):
                    latest[guest] = e
            return latest
        added, claimed, unarmed, armed = (newest(k) for k in ("guest_added", "guest_claimed", "guest_wake_unarmed", "guest_wake_set"))
        out = []
        for name, row in rows.items():
            why = unarmed.get(name)
            stale = why is None or (name in armed and (armed[name].get("seq") or 0) > (why.get("seq") or 0))
            out.append({"name": name, "revoked": bool(row.get("revoked_at")), "unseated": bool(row.get("unseated")),
                        "wake": (row.get("wake") or {"kind": "self_armed"})["kind"],
                        "joined": name in claimed, "added_by": ((added.get(name) or {}).get("meta") or {}).get("by"),
                        "unarmed_why": None if stale else why["meta"].get("why")})
        return out

    def revoke(self, name, by="jake", keep_name=False):
        """One revoke, one event: a name that is not a guest (a non-string included) or is already revoked is refused by
        name. The registry row is what refuses the credential, so a token file that will not unlink is named in the event and
        never turns a revoke that took into an error. -> {"name", "token_file_left"}. `keep_name` (P46-38, the seat tool's remove)
        is an UNSEAT: the same end of the credential, but the row is marked unseated and its wake dropped, so `reseat` can give the
        same name a new token; a plain revoke stays the permanent burn. The unseated row keeps the old token's stored verifier (dead:
        the file is gone and verify refuses a revoked row) until a reseat replaces it. A plain revoke of an UNSEATED row is allowed
        and makes it permanent (the unseated marker goes, so a reseat refuses it); a second unseat, or a revoke of a revoked row, is
        refused. A token file that will not unlink leaves the row ended all the same and names the file in `token_file_left`."""
        with self._lock:
            row = self._rows().get(name) if isinstance(name, str) else None
            if not row:
                raise GuestError(f"{name!r} is not a guest")
            if row.get("revoked_at") and (keep_name or not row.get("unseated")):
                raise GuestError(f"{name!r} is already {'unseated' if row.get('unseated') else 'revoked'}")

            def end(t):
                t[name].update({"revoked_at": int(time.time()), **({"unseated": True} if keep_name else {})})
                if keep_name:
                    t[name].pop("wake", None)
                else:
                    t[name].pop("unseated", None)
            jsonstore.update(self.path, end)
            self._tries.pop(name, None)
            left = None
            try:
                (self.dir / f"{name}.token").unlink()
            except FileNotFoundError:
                pass
            except OSError as e:
                left = e.strerror or str(e)
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC,
                      body=f"guest {name} {'unseated' if keep_name else 'revoked'}",
                      meta={"event": "guest_unseated" if keep_name else "guest_revoked", "guest": name, "by": by,
                            **({"token_file_left": left} if left else {})})
            return {"name": name, "token_file_left": left}

    def reseat(self, name, by="jake"):
        """P46-38: an unseated guest, seated again under the SAME name. Only a row `revoke(keep_name=True)` marked: a plain revoke is
        never reseated. A new token replaces the verifier (the old file is gone and its hash is dead), the epoch stays so the guest's
        history is its own, and `reseated_at` fences the wake ledger from nudges sent to its old session. The token file is written
        before the row, as in add. The new token's row carries no wake (a late set_wake from the old session cannot survive the
        reseat) and no last_seen, so the cockpit shows none until the guest's next call. -> {"name", "fingerprint", "reseated"};
        the owner's join prompt then claims it."""
        with self._lock:
            row = self._rows(strict=True).get(name) if isinstance(name, str) else None
            if not row:
                raise GuestError(f"{name!r} is not a guest")
            if not row.get("unseated"):
                raise GuestError(f"{name!r} is " + ("revoked, never reseated" if row.get("revoked_at") else "seated, not unseated"))
            token, at = secrets.token_urlsafe(32), self.clock()
            self.dir.mkdir(parents=True, exist_ok=True)
            (self.dir / f"{name}.token").write_text(token, encoding="utf-8")
            def seat_again(t):
                t[name].pop("unseated", None)
                t[name].pop("wake", None)
                t[name].update({"sha256": _sha(token), "revoked_at": None, "reseated_at": at})
            jsonstore.update(self.path, seat_again)
            self.last_seen.pop(name, None)
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC,
                      body=f"guest {name} reseated", meta={"event": "guest_reseated", "guest": name, "by": by, "fingerprint": _sha(token)[:16]})
            return {"name": name, "fingerprint": _sha(token)[:16], "reseated": int(at)}

    def verify(self, name, token):
        """The guest's own credential check. One refusal for an unknown name, a wrong token and a revoked guest alike for the
        caller, so the response never says which names exist."""
        row = self._rows().get(name) if isinstance(name, str) else None
        ok = bool(row) and not row.get("revoked_at") and isinstance(token, str) \
            and hmac.compare_digest(row["sha256"], _sha(token))
        if not ok:
            raise GuestError("guest credential refused")
        self.last_seen[name] = self.clock()
        return name

    def proof_key(self, name):
        """G81 Track D: the key the guest's proof is made with (attest.GUEST_CALL), or None for an unknown, malformed or revoked name.
        It is the stored sha256 of the token, so no raw token is read, and it has no side effect (verify stamps last_seen; this does not)."""
        row = self._rows().get(name) if isinstance(name, str) and NAME_RE.fullmatch(name) else None
        if not row or row.get("revoked_at"):
            return None
        try:
            return attest.ProofKey.of_verifier(row["sha256"])
        except (KeyError, ValueError):
            return None

    def unread(self, name):
        row = self._rows().get(name)
        if not row:
            return []
        done = bridge._delivered(self.store, name, bridge.READ_VIAS)
        names = {name, *roomconfig.qualified_names(name)}
        keep = bridge._keep_for(name, row["epoch"], None, done)
        evs = [e for e in projections.mail_where(self.store, lambda address, arc: address in names, keep)
               if names.intersection(to_of(e)) and e.get("from") != name
               and e["id"] not in done and bridge.is_since(e, row["epoch"])]
        return sorted(evs, key=lambda e: e.get("seq") or 0)

    def fan_out(self, kind, body, refs):
        """The owner's broadcast as directed mail: one event per guest live NOW (frm jake, to [guest], refs the broadcast), so
        unread and inbox serve it unchanged. -> {"sent": [names], "failed": [{"name", "error"}]}; one guest's failed write
        never stops the others."""
        sent, failed = [], []
        for name, row in sorted(self._rows().items()):
            if row.get("revoked_at"):
                continue
            try:
                db.record(self.log, self.store, frm="jake", to=[name], kind=kind, arc=config.ROOM_ARC, body=body,
                          refs=refs, meta={"broadcast": True})
                sent.append(name)
            except Exception as e:                # noqa: BLE001 — named in the answer, not raised past the guests that follow
                failed.append({"name": name, "error": f"{type(e).__name__}: {e}"})
        return {"sent": sent, "failed": failed}

    def history(self, name):
        """(the guest's own mail, oldest first; its delivery receipts): what it sent and what was addressed to it."""
        row = self._rows().get(name)
        if not row:
            return [], []
        # ts is whole seconds: the first second at or after the epoch is the smallest ts is_since can accept.
        floor = datetime.fromtimestamp(math.ceil(row["epoch"]), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        names = [name, *roomconfig.qualified_names(name)]
        mine = {e["id"]: e for e in self.log.mail_to(names, None, floor) + self.log.mail_from(name, floor)
                if bridge.is_since(e, row["epoch"])}
        return sorted(mine.values(), key=lambda e: e["source"]["rowid"]), self.log.by_kind("delivered", chair=name)

    def rows(self):
        out = []
        for name, row in sorted(self._rows().items()):
            seen = self.last_seen.get(name)
            out.append({"name": name, "revoked": bool(row.get("revoked_at")), "unseated": bool(row.get("unseated")), "added": row["epoch"],
                        "unread": 0 if row.get("revoked_at") else len(self.unread(name)),
                        "last_seen": None if seen is None else int(seen),
                        "wake": row.get("wake") or {"kind": "self_armed"},
                        "wake_failing": self._tries.get(name, {}).get("n", 0) >= WAKE_TRIES})
        return out

    # ---- the wake (oc#227) -------------------------------------------------------------------------------------------
    def set_wake(self, name, kind, thread=None, by="jake", session=None, extra=None):
        """OC's `guest op wake`: how the room nudges this guest when mail waits. -> {"name", "wake"}. Raises GuestError. Each
        pushed kind takes its own address key, refused for every other kind, so a row never hides which address it holds."""
        row = self._rows(strict=True).get(name) if isinstance(name, str) else None
        if not row or row.get("revoked_at"):
            raise GuestError(f"{name!r} is not a live guest")
        if kind not in WAKE_KINDS:
            raise GuestError(f"wake kind must be one of {list(WAKE_KINDS)}, got {kind!r}")
        given = {"thread": thread, "session": session}
        for key, owner, what in (("thread", "codex_queue", "the app's Codex thread id"),
                                 ("session", "claude_remote", "the guest's Claude Code session id")):
            if kind == owner and not (isinstance(given[key], str) and THREAD_RE.fullmatch(given[key])):
                raise GuestError(f"{owner} needs {key}, {what} (a lowercase UUID)")
            if kind != owner and given[key] is not None:
                raise GuestError(f"{kind} takes no {key}")
        wake = {"kind": kind, **{k: v for k, v in given.items() if v}}
        jsonstore.update(self.path, lambda t: t[name].update({"wake": wake}))
        self._tries.pop(name, None)
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC,
                  body=f"guest {name} wake set to {kind}", meta={"event": "guest_wake_set", "guest": name, "by": by, **wake, **(extra or {})})
        return {"name": name, "wake": wake}

    def _last_wake(self, name):
        """(the mail ids, when the room clock read, the Codex thread) of the newest `guest_wake` event for this guest: the room's
        events are the only ledger. The time is None for an event that carries none (it predates the latch), ids are empty with no
        event, and a knock names no thread."""
        mine = [e for e in self.store.bucket(("event", "guest_wake")) if (e.get("meta") or {}).get("guest") == name]
        fence = (self._rows().get(name) or {}).get("reseated_at")          # P46-38: a nudge sent before a reseat went to the old session
        if fence is not None:
            mine = [e for e in mine if isinstance(e["meta"].get("at"), (int, float)) and e["meta"]["at"] >= fence]
        if not mine:
            return set(), None, None
        meta = max(mine, key=lambda e: e.get("seq") or 0)["meta"]
        at = meta.get("at")
        return set(meta.get("covered") or ()), at if isinstance(at, (int, float)) else None, meta.get("thread")

    def _written(self, wake):
        """When the guest's activity file was last written, or None when it is absent or unreadable. Codex: the thread's rollout.
        Claude: the session's transcript, ~/.claude/projects/<slug>/<session>.jsonl, by mtime only (the registry's `busy` lags,
        remote_knock v0.4)."""
        try:
            files = (self.sessions.rglob(f"*-{wake['thread']}.jsonl") if wake["kind"] == "codex_queue"
                     else self.transcripts.glob(f"*/{wake['session']}.jsonl"))
            return max((f.stat().st_mtime for f in files), default=None)
        except OSError:
            return None

    def _quiet(self, written):
        """False while the guest's activity file was written (`written`, as _written answers) under WAKE_QUIET_S ago: the app is
        mid-turn. True when it is quiet, absent or unreadable. An absent transcript is quiet because the helper refuses a session
        that is not running."""
        return written is None or self.clock() - written >= WAKE_QUIET_S

    def _outstanding(self, name, wake, ids, written):
        """-> (outstanding, age, sent_at, thread): whether guest `name`'s newest nudge still waits for one of the unread `ids` (wake_pass
        documents the rule). `written` is a no-argument read of the guest's activity time, called only when the rule needs it."""
        codex = wake["kind"] == "codex_queue"
        covered, at, thread = self._last_wake(name)
        latched = bool(covered.intersection(ids)) and at is not None and (not codex or thread == wake["thread"])
        age = self.clock() - at if latched else 0
        outstanding = latched and (age < WAKE_REARM_S or (codex and written() is not None and written() <= at))
        return outstanding, age, at, thread

    def park_hold(self, name):
        """Why parking this room would cut guest `name` off while in use, or None: being registered is not use (room/park_gate.py).
        It holds when the guest called this room under WAKE_REARM_S ago (last_seen is memory only), its activity file says it is
        mid-turn, or it has a wake it has not read. That last one stops holding at WAKE_STALL_S: a closed Codex app never advances
        its rollout, so without the bound its queued nudge would block Park for good. Raises GuestError when the registry will not read."""
        row = self._rows(strict=True).get(name)
        if not row or row.get("revoked_at"):
            return None
        seen = self.last_seen.get(name)
        if seen is not None and self.clock() - seen < WAKE_REARM_S:
            return f"called this room {int(self.clock() - seen)} s ago"
        wake = row.get("wake") or {}
        if wake.get("kind") not in PUSHED_KINDS:
            return None
        written = functools.cache(functools.partial(self._written, wake))
        if not self._quiet(written()):
            return "is mid-turn"
        outstanding, age, _, _ = self._outstanding(name, wake, [e["id"] for e in self.unread(name)], written)
        return "has an unread wake" if outstanding and age < WAKE_STALL_S else None

    def _queue(self, thread, text):
        """`codex queue` on the pinned exe: -> None on success, else why it did not (named, never raised)."""
        from . import codex
        try:
            done = self.run([codex.pinned_exe(), "queue", "--thread", thread, "--message", text], capture_output=True,
                            text=True, timeout=QUEUE_TIMEOUT_S, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError, codex.CodexError) as e:
            return f"{type(e).__name__}: {e}"
        return None if done.returncode == 0 else f"exit {done.returncode}: {(done.stderr or done.stdout or '').strip()[-200:]}"

    def _knock(self, session):
        """The helper (room/claude_knock.py) knocks the session's Remote Control: -> None on success, else why, named from its
        exit code alone. The daemon never reads the token, and the helper's output is never read, so none of it reaches an
        event. Each call re-resolves the session's process and bridge."""
        try:
            done = self.run([sys.executable, "-m", "room.claude_knock", session], cwd=config.REPO, timeout=KNOCK_TIMEOUT_S,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            return f"timed out after {KNOCK_TIMEOUT_S} s; the knock may have landed"
        except (OSError, subprocess.SubprocessError) as e:
            return f"the knock helper did not run ({type(e).__name__})"
        rc = done.returncode
        return None if rc == 0 else f"exit {rc}: {claude_knock.REASONS.get(rc, 'unknown exit code')}"

    def wake_pass(self):
        """The poller's pass: nudge each live codex_queue guest (one fixed line queued on its thread) and claude_remote guest (one
        fixed line knocked into its session). At most one nudge is OUTSTANDING per guest: the newest `guest_wake` event holds the
        unread ids it covered and when it was sent, and while any of them is still unread and it is younger than WAKE_REARM_S,
        no further nudge goes, new mail included (the waiting one will find it, and each extra one costs the app a turn on an
        empty inbox). Reading the mail through inbox clears it. Past that age a knock goes again, one per interval while the mail
        stays unread. A Codex entry goes again only if activity was observed on its thread since it (the rollout's mtime, which
        does not prove the entry was consumed); without it the entry stays outstanding and, after WAKE_STALL_S, OC is told once.
        A thread with no readable rollout has no activity to observe: its entry goes again every WAKE_REARM_S like a knock, with
        no stall notice, and a full queue is retried on that same interval.
        An entry queued on another thread holds nothing back. The event is the ledger, so a restart keeps it. A failure is an
        event and a retry in WAKE_RETRY_S, WAKE_TRIES times, then OC is told once. The count is in memory, so a restart starts it
        again. An exhausted wake stays stopped, new mail included, until the unread mail clears or OC re-sets the wake.
        A Codex thread whose queue is full (QUEUE_CAP_TEXT) is no transient: one `guest_wake_capped` event, a say to OC and the
        guest's owner, and no queue call until the thread's rollout is written after it (with no rollout: until WAKE_REARM_S
        passes); then one try (_capped says when it binds). self_armed and none are never pushed to."""
        for name, row in sorted(self._rows().items()):
            wake = row.get("wake") or {}
            if row.get("revoked_at") or wake.get("kind") not in PUSHED_KINDS:
                continue
            ids = [e["id"] for e in self.unread(name)]
            if not ids:
                self._tries.pop(name, None)
                continue
            tries = self._tries.setdefault(name, {"n": 0, "next": 0})
            codex = wake["kind"] == "codex_queue"
            written = functools.cache(functools.partial(self._written, wake))      # one file read a pass, only if a rule asks
            outstanding, age, at, thread = self._outstanding(name, wake, ids, written)
            if outstanding and codex and age >= WAKE_STALL_S:
                self._tell_stalled(name, thread, at)
            if outstanding or tries["n"] >= WAKE_TRIES or self.clock() < tries["next"] or not self._quiet(written()):
                continue
            capped = self._capped(name, wake, ids) if codex else None
            if capped and (self.clock() - capped["at"] < WAKE_REARM_S if written() is None else written() <= capped["at"]):
                continue                        # the thread's queue is full and it has not run since (or, unseen, not long enough)
            key = "thread" if codex else "session"
            why = self._queue(wake["thread"], WAKE_TEXT.format(name=name)) if codex else self._knock(wake["session"])
            meta = {"guest": name, key: wake[key], "covered": ids}
            if why is not None and codex and QUEUE_CAP_TEXT in why:
                tries.update(n=0, next=0)       # a full queue is a state, not a transient: no three-try burn
                self._latch_cap(name, wake["thread"], ids, why, capped, meta)
                continue
            if why is None:
                # A crash between the nudge and this event, or a knock that timed out after landing, repeats the nudge once:
                # accepted (a second one costs an empty inbox read).
                tries.update(n=0, next=0)
                db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC,
                          body=f"guest {name}: wake {'queued on its thread' if codex else 'knocked into its session'}",
                          meta={"event": "guest_wake", **meta, "at": self.clock()})
                continue
            tries.update(n=tries["n"] + 1, next=self.clock() + WAKE_RETRY_S)
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC,
                      body=f"guest {name}: wake failed ({tries['n']} of {WAKE_TRIES}): {why}",
                      meta={"event": "guest_wake_failed", "tries": tries["n"], "why": why, **meta})
            if tries["n"] == WAKE_TRIES:
                self._tell_oc(f"guest {name}: the wake failed {WAKE_TRIES} times ({why}); mail waits unread and is not "
                              f"woken. Check the {key} {wake[key]}"
                              f"{'' if codex else ' and that Remote Control is on in its window'}.")

    def _capped(self, name, wake, ids):
        """The meta of this guest's newest `guest_wake_capped` event while it still binds, else None. It binds for the current
        Codex thread only, while some mail it covered is unread, and only if no later `guest_wake` (a successful retry) or
        `guest_wake_set` (the wake was reset) exists and it is not older than a reseat: a replacement session is never held by it."""
        def mine(kind):
            return [e for e in self.store.bucket(("event", kind)) if (e.get("meta") or {}).get("guest") == name]
        caps = mine("guest_wake_capped")
        if not caps:
            return None
        last = max(caps, key=lambda e: e.get("seq") or 0)
        seq, meta = last.get("seq") or 0, last["meta"]
        fence = (self._rows().get(name) or {}).get("reseated_at")
        if any((e.get("seq") or 0) > seq for kind in ("guest_wake", "guest_wake_set") for e in mine(kind)):
            return None
        if not isinstance(meta.get("at"), (int, float)) or (fence is not None and meta["at"] < fence):
            return None
        return meta if meta.get("thread") == wake.get("thread") and set(meta.get("covered") or ()) & set(ids) else None

    def _latch_cap(self, name, thread, ids, why, prev, meta):
        """A `codex queue` refused for the thread's full queue: one `guest_wake_capped` event records it (the ledger a restart
        replays). The first cap for this unread batch is a say to OC and the guest's owner; a repeat for mail `prev` already
        covered is a quiet system event that re-latches, so the one re-probe per thread activity (with no readable rollout: after
        WAKE_REARM_S, 900 s) never re-alerts."""
        meta = {"event": "guest_wake_capped", **meta, "why": why, "at": self.clock()}
        if prev and set(ids) <= set(prev["covered"]):
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC,
                      body=f"guest {name}: the thread's queue is still full", meta=meta)
            return
        self._tell_oc(f"guest {name}: Codex thread {thread} has a full queue (100 submissions), so its {len(ids)} unread mail "
                      "cannot be woken. Nothing is queued again until the thread next runs (or, with no readable rollout, 15 minutes "
                      "pass), then one try. Open the thread in the app so it runs and drains." + self._owner_line(name), meta, self._owner(name))

    def _owner(self, name):
        """The chair that added guest `name` (its newest guest_added event's `by`) when that is a chair of this room's arc, else
        None: the owner, a steward:<receipt> add and an unknown name have no chair to tell."""
        added = [e for e in self.store.bucket(("event", "guest_added")) if (e.get("meta") or {}).get("guest") == name]
        by = max(added, key=lambda e: e.get("seq") or 0)["meta"].get("by") if added else None
        return by if isinstance(by, str) and roomconfig.current().arc_of(by) == config.ROOM_ARC else None

    def _owner_line(self, name):
        owner = self._owner(name)
        return f" Owner: {owner}." if owner else " Owner unresolved (not a chair of this room), so only OC is told."

    def _tell_stalled(self, name, thread, at):
        """Once per Codex entry (guest and send time): the alert to OC and the owner is its own record, so a restart does not repeat it."""
        if any((e["meta"].get("guest"), e["meta"].get("nudged")) == (name, at)
               for e in self.store.bucket(("event", "guest_wake_stalled"))):
            return
        self._tell_oc(f"guest {name}: a wake queued on thread {thread} over {WAKE_STALL_S // 60} min ago has seen no activity on "
                      "that thread since, and mail waits unread. No second one is queued without it. Check the thread in the app."
                      + self._owner_line(name),
                      {"event": "guest_wake_stalled", "guest": name, "thread": thread, "nudged": at}, self._owner(name))

    def _tell_oc(self, text, meta=None, owner=None):
        meta = meta or {"event": "guest_wake_gave_up"}
        oc = sorted(roomconfig.current().holders("OC", config.ROOM_ARC))
        if owner:
            oc = sorted({*oc, owner})
        if oc:
            db.record(self.log, self.store, frm="room", to=oc, kind="say", arc=config.ROOM_ARC, body=text, meta=meta)
        else:
            db.record(self.log, self.store, frm="room", to=["jake"], kind="ask", arc=config.ROOM_ARC, body=f"- A1: {text}",
                      meta=meta)
