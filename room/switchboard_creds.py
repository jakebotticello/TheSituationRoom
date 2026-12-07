"""The switchboard's credential store (P21-1 contract §4): read, verify, issue and revoke. Nothing here rotates or logs a token.
Issue runs from the Steward itself (`ensure_fleet`, P21-60: at boot, and never before every registered room reports the secret
fence) or from an operator's command, which stays as the repair for a pair left inconsistent. There is no machine token: machine
routes are judged by the cockpit frame's connection (P21-60/62), and any machine.token file left on disk is never read or touched.

    <switchboard_secret>\\room\\<room_id>.token   one per room: the verifier for that room's outbound token, authorizes auth="room"
                                               routes as that room
    <room_home>\\state\\switchboard_outbound.token the room's own copy of that token, written first at issue (contract §4)
    <switchboard_secret>\\deliver\\<room_id>.token the switchboard's token for calling that room (role 3), distinct from the other two
    <room_home>\\state\\switchboard_deliver.token  the room's verifier for it, written first at issue; the room checks it locally

<switchboard_secret> is %LOCALAPPDATA%\\TSaR\\switchboard_secret (resolve.switchboard_secret_dir), a product secret no seat
reads (resolve.secret_roots). The files are read on every check, so a token issued later needs no restart. A missing, empty,
unreadable or too-short token file is "not issued": every route that needs it stays closed. No token is ever returned, logged
or put in an error. Role 3 covers only the room's named switchboard->room operations; the room's own check is `deliver_ok`.
"""
import hmac
import os
import pathlib
import secrets
import sys
import threading

from . import coderef, registry, resolve, service

MIN_LEN = 32
_ISSUE = threading.Lock()
_FLEET = threading.Lock()
BLOCKED = "credentials blocked"      # the start of every fleet result line that issued nothing


class CredentialError(RuntimeError):
    """A refused issue or revoke. The message names the room and the reason, never a token or a path."""
ROOM_DIR = "room"
SUFFIX = ".token"
ROOM_COPY = ("state", "switchboard_outbound.token")      # under the registered room's home: the room's cached copy of its own token
DELIVER_DIR = "deliver"
DELIVER_COPY = ("state", "switchboard_deliver.token")    # under the registered room's home: the verifier of the switchboard's delivery token


def read_token(path):
    """The file's token, or None when it is missing, unreadable, too short or not plain ASCII."""
    try:
        text = pathlib.Path(path).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if len(text) >= MIN_LEN and text.isprintable() else None


def _same(given, issued):
    return hmac.compare_digest(given.encode("utf-8", "replace"), issued.encode("ascii"))


def deliver_ok(given, room_home):
    """Whether `given` is the delivery token this room's own verifier holds. Read on every check, no network, no boot fetch; a missing,
    short or unreadable verifier, or a non-string `given`, is False. A machine or room-outbound token never matches: only this file."""
    issued = read_token(pathlib.Path(room_home).joinpath(*DELIVER_COPY))
    return isinstance(given, str) and issued is not None and _same(given, issued)


def _registered():
    """The ids in the registry now, read fresh on every check. Raises when the registry will not read."""
    return set(registry.load())


def _home_of(room_id):
    """A registered room's stored home, a legacy `steward` row's included; the builtin Steward's descriptor home only for an
    unregistered `steward`, so a legacy home is never redirected (revw 577902). Raises when the registry will not read or the id
    is neither."""
    rows = registry.load()
    if room_id in rows:
        return rows[room_id]["room_home"]
    if room_id == service.ID:
        return service.steward(coderef.ROOT).home
    raise registry.RegistryError(f"no room {room_id!r} is registered")


class Store:
    def __init__(self, root=None, registered=None, homes=None):
        self.root = pathlib.Path(root or resolve.switchboard_secret_dir())
        self.registered = registered or _registered
        self.homes = homes or _home_of

    def _rooms(self):
        """-> [(room_id, token)] for every well-formed room token file."""
        folder = self.root / ROOM_DIR
        try:
            files = sorted(folder.glob("*" + SUFFIX))
        except OSError:
            return []
        rows = ((path.name[:-len(SUFFIX)], read_token(path)) for path in files)
        return [(room_id, token) for room_id, token in rows if token and registry.ID.fullmatch(room_id)]

    def issued(self):
        """Whether any room token is issued; with none, every route that needs one stays closed."""
        return bool(self._rooms())

    def known(self):
        """The ids an issued credential may name (issue's id check): the registered rooms and the builtin Steward. This is
        recognition, not eligibility: fleet_blockers decides issuance, and the builtin is eligible only while `owned`. room() and
        deliver() also need an unregistered `steward` token to be the builtin's own (_builtin_holds). Raises when the registry will
        not read, so every caller fails closed."""
        return self.registered() | {service.ID}

    def _builtin_holds(self, parts, token):
        """Whether the builtin Steward's descriptor home holds `token` at `parts`: an unregistered `steward` credential is the
        builtin's only then. A legacy verifier that outlived its row (a revoke that failed, a hand-edited registry) matches no
        builtin copy and fails closed, untouched (f-r 580056 F1)."""
        try:
            held = read_token(self._home(service.ID).joinpath(*parts))
        except CredentialError:
            return False
        return isinstance(token, str) and held is not None and _same(token, held)

    def holds_builtin(self, token):
        """Whether `token` is the builtin Steward's own outbound credential (its descriptor home holds it), as no registry row's is."""
        return self._builtin_holds(ROOM_COPY, token)

    def room(self, token):
        """-> the room id whose token this is, or None. None for a token that is also another room's (ambiguous), for a room that
        is not in the registry now, and for an unregistered `steward` token its builtin home doesn't hold; an unreadable registry
        fails closed. Every token is compared, so the time taken does not name a match."""
        rooms = [room_id for room_id, issued in self._rooms() if _same(token, issued)]
        if len(rooms) != 1:
            return None
        try:
            if rooms[0] in self.registered():
                return rooms[0]
            return rooms[0] if rooms[0] == service.ID and self._builtin_holds(ROOM_COPY, token) else None
        except Exception:
            return None

    def _fresh(self, who):
        """A new token that equals none on disk."""
        token = secrets.token_urlsafe(32)
        held = [*(self.root / ROOM_DIR).glob("*" + SUFFIX), *(self.root / DELIVER_DIR).glob("*" + SUFFIX)]
        if any(read_token(other) == token for other in held):
            raise CredentialError(f"{who}: the generated token collided with an issued one; nothing was written")
        return token

    @staticmethod
    def _write_new(path, token):
        """Exclusive-create `path` holding `token`, flushed to disk. A failure after the file exists removes that partial file; a
        FileExistsError leaves the file alone, since this call did not make it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "x", encoding="ascii") as stream:
            try:
                stream.write(token)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.close()
                path.unlink(missing_ok=True)
                raise

    def _home(self, room_id):
        """The registered room's home, an absolute path. Any failure is a named refusal without the path."""
        try:
            home = self.homes(room_id)
        except Exception:
            raise CredentialError(f"room {room_id}: its home will not resolve") from None
        if not isinstance(home, str) or not pathlib.Path(home).is_absolute():
            raise CredentialError(f"room {room_id}: its registered home is not an absolute path")
        return pathlib.Path(home)

    def issue_room(self, room_id):
        """Issue a REGISTERED room's credential: one token, the room's copy written FIRST (<room_home>\\state\\switchboard_outbound.token),
        then the switchboard's verifier once that copy is on disk. Returns nothing: the token goes to no stdout, response or log, so
        the room's own copy is the only place a room token exists besides the verifier. An unregistered id, an unresolvable home or
        either destination already occupied or unwritable is refused by name, and a failed attempt removes only the files it made;
        the verifier is never left without the room's copy."""
        self._issue(room_id, lambda home: ((home.joinpath(*ROOM_COPY), "the room's copy"),
                                           (self.root / ROOM_DIR / (room_id + SUFFIX), "the switchboard's verifier")))

    def issue_deliver(self, room_id):
        """Issue a REGISTERED room's delivery credential (role 3) the same way: the room's verifier
        (<room_home>\\state\\switchboard_deliver.token) FIRST, then the switchboard's token (deliver\\<room_id>.token), so the switchboard
        never holds a token the room cannot check. Same refusals and rollback as issue_room; returns nothing."""
        self._issue(room_id, lambda home: ((home.joinpath(*DELIVER_COPY), "the room's delivery verifier"),
                                           (self.root / DELIVER_DIR / (room_id + SUFFIX), "the switchboard's delivery token")))

    def deliver(self, room_id):
        """-> the switchboard's token for calling this registered room, or None (not issued, unreadable, the room is not in the
        registry now, or an unregistered `steward` token its builtin home doesn't hold). Only the switchboard's sender reads it; no
        route returns it."""
        return self._held(DELIVER_DIR, DELIVER_COPY, room_id)

    def outbound(self, room_id):
        """-> the verifier of this registered room's outbound token (the switchboard's file under room\\), or None on the same terms as
        deliver(): never the delivery file, never a caller's word for which key. Used only to prove the switchboard to that room's sender
        (attest.py); no route returns it."""
        return self._held(ROOM_DIR, ROOM_COPY, room_id)

    def _held(self, folder, copy, room_id):
        if not isinstance(room_id, str) or not registry.ID.fullmatch(room_id):
            return None
        try:
            registered = room_id in self.registered()
        except Exception:
            return None
        if not registered and room_id != service.ID:
            return None
        token = read_token(self.root / folder / (room_id + SUFFIX))
        return token if registered or self._builtin_holds(copy, token) else None

    def _pairs(self, room_id):
        """-> [(role, issue, room's file, switchboard's file)] for one registered room, the room's home resolved now."""
        home = self._home(room_id)
        return [("outbound", self.issue_room, home.joinpath(*ROOM_COPY), self.root / ROOM_DIR / (room_id + SUFFIX)),
                ("delivery", self.issue_deliver, home.joinpath(*DELIVER_COPY), self.root / DELIVER_DIR / (room_id + SUFFIX))]

    def _ensure_room(self, room_id):
        """-> one result phrase for this room. A pair with neither file is issued; a pair whose two files are valid tokens and equal
        is left alone; anything else (one file, unreadable, short, unequal) is named and not touched, never rotated."""
        try:
            pairs = self._pairs(room_id)
        except CredentialError as error:
            return f"skipped: {error}"
        said = []
        for role, issue, mine, theirs in pairs:
            held, kept = read_token(mine), read_token(theirs)
            if held is not None and held == kept:
                said.append(f"{role} present")
            elif mine.exists() or theirs.exists():
                said.append(f"{role} skipped: the two files are not one valid token, left untouched")
            else:
                try:
                    issue(room_id)
                    said.append(f"{role} issued")
                except CredentialError as error:
                    said.append(f"{role} skipped: {error}")
        return ", ".join(said)

    def fleet_blockers(self, rows):
        """-> (the fleet's ids, why the fleet is not ready: [] when every one is covered by up, error-free rows reporting
        secret_fence). `rows` are the switchboard's probe rows (switchboard.fleet_rows()): the fleet is the registered ids, plus
        the builtin Steward while it has a row, which it has unless it is genuinely absent. Every row is judged, so two rows of one
        id never shadow each other, and a registered `steward` beside the builtin blocks outright: adopting either is an orch/revw
        decision. A registered `steward` keeps today's gates only while it has no builtin row beside it: off 8781 with that port
        refused and no host Steward running. One on 8781 that answers always has the builtin row too (the probe can't tell them
        apart), so it blocks. The builtin also needs `owned`, its answer from this host's own runtime. A registered room proved
        stopped (`stopped`, from switchboard.prove_stopped) is left out of `ids` and does not block. An unreadable registry
        raises."""
        ids, blocked, excluded = self._judge(rows)
        return [room_id for room_id in ids if room_id not in excluded], blocked

    def _judge(self, rows):
        """-> (the fleet's ids, the blockers, {excluded id: evidence}); see `_assess`."""
        ids, items, excluded = self.assess(rows)
        return ids, [text for text, _ in items], excluded

    def assess(self, rows):
        """-> (the fleet's ids, [(blocker, overridable)], {excluded id: evidence}). A row `switchboard.prove_stopped` marked `stopped`
        is excluded from issuance instead of blocking, but only when EVERY row of its id is stopped and none of them blocks: the
        conflict and identity checks run first, so a stopped row never shadows a second row of the same id.
        `overridable` is the operator command's closed list (`--despite-blockers`): a room up but unfenced, and the builtin
        Steward's ownership. Every other blocker (no probe row, a collision, an error, a down room the proof did not prove) is not."""
        by_id = {}
        for row in rows:
            by_id.setdefault(row.get("id"), []).append(row)
        registered, builtin = self.registered(), {row.get("id") for row in rows if row.get("builtin")}
        ids, items, excluded = sorted(registered | ({service.ID} & builtin)), [], {}
        for room_id in ids:
            mine, before = by_id.get(room_id) or [None], len(items)
            for row in mine:
                if row is None:
                    items.append((f"{room_id} has no probe row", False))
                elif row.get("builtin") and room_id in registered:
                    items.append((f"{room_id} is both a registry row and the builtin Steward; adopting one needs an orch/revw decision",
                                  False))
                elif row.get("stopped") is True and not row.get("builtin"):
                    pass                      # a proved-stopped candidate: excluded below if nothing else on this id blocks
                elif row.get("error"):
                    items.append((f"{room_id} {row['error']}", False))
                elif not row.get("up"):
                    items.append((f"{room_id} is not up" + (f" ({row['stopped_why']})" if row.get("stopped_why") else ""), False))
                elif row.get("secret_fence") is not True:
                    items.append((f"{room_id} does not report the secret fence", True))
                elif row.get("builtin") and row.get("owned") is not True:
                    items.append((f"{room_id}: its port does not answer as this host's own running Steward", True))
            if len(items) == before and all(row is not None and row.get("stopped") is True for row in mine):
                excluded[room_id] = mine[0].get("stopped_why") or ""
        return ids, items, excluded

    def ensure_fleet(self, rows, proceed=None):
        """-> result lines (never a token or path). Issues each registered room's two credential pairs only when EVERY registered
        room is fenced, because one unfenced room's chair can read the shared folder and so every room's token. Any other row
        blocks the whole fleet, named, and nothing is issued (credentials already issued stay valid). One fleet pass at a time. An
        unreadable registry raises. `rows` may be a callable, read once inside the pass so they are fresh; `proceed`, when given, is
        asked inside the pass before the rows are read and again after them, before any write, and a false answer returns None (the caller's arm was superseded
        or its window ended while this pass waited its turn)."""
        with _FLEET:
            if proceed is not None and not proceed():
                return None
            fleet = rows() if callable(rows) else rows
            ids, blocked, excluded = self._judge(fleet)
            if blocked:
                return [f"{BLOCKED}, nothing issued: " + "; ".join(blocked)]
            if proceed is not None and not proceed():         # asked again: the rows() probe above can outlast the arm or its window
                return None
            linking = any(row.get("builtin") and row.get("owned") is True and row.get("id") == service.ID for row in fleet)
            return [f"credentials {room_id}: " + (f"not issued, stopped ({excluded[room_id]})" if room_id in excluded
                                                  else self._ensure_room(room_id) + self._link_phrase(room_id, linking, ids))
                    for room_id in ids]

    def _link_phrase(self, room_id, linking, ids):
        """P23-120: ", steward link <present|issued|repaired|skipped: why>" for a room of the fleet pass, "" for the Steward itself. The link
        is a third per-room pair issued in this same locked, gated pass (steward_link.Links.ensure takes no lock). `linking` is true only
        when the fleet holds this host's OWN running builtin Steward row (builtin and owned), never a registered `steward` id, which names
        a legacy home and never receives a link: that case is named. With no `steward` id at all (the boot pass before the Steward exists,
        or it is not running) no link is written and there is no phrase; the host's second pass and the boot watcher run again once
        it is up."""
        from . import steward_link          # imported when used: steward_link imports this module
        if room_id == service.ID:
            return ""
        if linking:
            return ", steward link " + steward_link.Links(self).ensure(room_id)
        return ", steward link skipped: a registered steward row is not the builtin Steward" if service.ID in ids else ""

    def _issue(self, room_id, targets_for):
        """The shared issue: `targets_for(home)` -> the (path, name) pairs in write order, the room's file first."""
        if not isinstance(room_id, str) or not registry.ID.fullmatch(room_id):
            raise CredentialError("not a room id")
        who = f"room {room_id}"
        try:
            known = room_id in self.known()
        except Exception:
            raise CredentialError(f"{who}: the registry will not read; nothing issued") from None
        if not known:
            raise CredentialError(f"{who} is not registered; nothing issued")
        targets = targets_for(self._home(room_id))
        with _ISSUE:
            for path, name in targets:
                if path.exists():
                    raise CredentialError(f"{who} already has {name}; remove both by hand first (rotation is not built)")
            self._publish(who, self._fresh(who), targets)

    def _publish(self, who, token, targets):
        """Write `token` to each (path, name) in order. A failure removes what this call already wrote and raises, named; a removal
        that itself fails is named too, since the room's copy would then be left behind."""
        made = []
        try:
            for path, name in targets:
                try:
                    self._write_new(path, token)
                except FileExistsError:
                    raise CredentialError(f"{who} already has {name}") from None
                except OSError as error:              # named by class only: an OSError message carries the path
                    raise CredentialError(f"{who}: {name} could not be written ({type(error).__name__})") from None
                made.append(path)
        except BaseException as failure:
            stuck = []
            for path in made:
                try:
                    path.unlink(missing_ok=True)
                except OSError as error:
                    stuck.append(type(error).__name__)
            if stuck:
                raise CredentialError(f"{failure}; the room's copy was left behind and must be removed by hand ({stuck[0]})") from None
            raise

    def revoke_room(self, room_id, room_home=None):
        """Delete all four of this room's files, both roles: the switchboard's verifier and the room's own copy (role 2), the
        switchboard's delivery token and the room's delivery verifier (role 3). `room_home` is the removed registry row's home when
        the caller has it (unregister does: the row is gone by now); otherwise it resolves through the registry.
        -> "revoked" when any existed, "absent" when none did. Every delete is tried; any failure raises, naming each."""
        if not isinstance(room_id, str) or not registry.ID.fullmatch(room_id):
            raise CredentialError("not a room id")
        failed, removed = [], False
        try:
            home = pathlib.Path(room_home) if room_home is not None else self._home(room_id)
            if not home.is_absolute():
                raise ValueError
        except (CredentialError, TypeError, ValueError):
            home = None
            failed.append("the room's copy was not located")
        targets = [(self.root / ROOM_DIR / (room_id + SUFFIX), "the switchboard's verifier"),
                   (self.root / DELIVER_DIR / (room_id + SUFFIX), "the switchboard's delivery token")]
        if home is not None:
            targets += [(home.joinpath(*ROOM_COPY), "the room's copy"), (home.joinpath(*DELIVER_COPY), "the room's delivery verifier")]
        for path, name in targets:
            try:
                path.unlink()
                removed = True
            except FileNotFoundError:
                pass
            except OSError as error:
                failed.append(f"{name} was not deleted ({type(error).__name__})")
        if failed:
            raise CredentialError(f"room {room_id}: credential not revoked: " + "; ".join(failed))
        return "revoked" if removed else "absent"


if __name__ == "__main__":
    sys.exit("the operator command moved: python -m room.switchboard_creds_cli issue-room|issue-deliver <room id> (run it in your own terminal)")
