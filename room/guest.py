"""The guest connector (oc#202, guest_contract.md §3): `python -m room.guest <name>`.

An app that speaks MCP over stdio (Claude Cowork, ChatGPT Desktop) names this command and the guest, never a token. The
connector reads the guest's token from the state\\guests\\<name>.token of the room that ROOM_ID names (found in the
registry) as the owner's own process, and relays each JSON-RPC line the app writes to POST /guest/mcp, writing the room's answer
back as one line. It adds nothing: the room is the authority.
A line that cannot be delivered gets a JSON-RPC error with the app's own id, so the app never waits on silence.
"""
import json
import os
import pathlib
import sys
import urllib.parse

from . import attest, guests, local_http, registry, service

TIMEOUT_S = 30
PROVE_PATH = "/guest/prove"        # the room's proof challenge for a guest (server.Handler._prove_guest)
REPLY_CAP = 1 << 20                # the most of a room answer that is shown; a longer one is a named error, never a cut line


class GuestError(RuntimeError):
    """A room or token that cannot be reached, by name. The connector turns it into an exit; the switchboard answers with it."""


def locate(room_id):
    """(the relay endpoint, the guest token folder) of the room `room_id` names (oc#289 12c): its registry row gives the
    port and the room home, so there is no default room. The room binds 127.0.0.1 only, and the guest's bearer goes wherever
    the endpoint points, so it names that origin or refuses by name (local_http.check, the same test every bearer client
    sends through). There is no ROOM_URL: the registry is the one address, and the builtin Steward room's descriptor stands in for its missing row."""
    try:
        row = service.lookup(room_id)
    except registry.RegistryError as e:
        raise GuestError(f"room.guest: ROOM_ID {room_id!r} is not a room: {e}")
    try:
        endpoint = local_http.check(f"http://{local_http.HOST}:{row['port']}/guest/mcp")
    except local_http.BadRoomURL as e:
        raise GuestError(f"room.guest: room {room_id!r} has no local address: {e}")
    return endpoint, pathlib.Path(row["room_home"]) / "state" / "guests"


def connection():
    """locate() for the room ROOM_ID names; a connector with no room, or one that cannot be reached, exits."""
    room_id = os.environ.get("ROOM_ID")
    if not room_id:
        raise SystemExit("room.guest: ROOM_ID is not set; the connector entry from the room's guest tool carries it")
    try:
        return locate(room_id)
    except GuestError as e:
        raise SystemExit(str(e))


def read_token(name, directory):
    path = directory / f"{name}.token"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise GuestError(f"room.guest: no token for guest {name!r} ({path.name}): {e.strerror or e}. The OC adds the guest first "
                         "(room tool guest op=add), or the owner in Settings > Guests.")


def token_of(name, directory):
    try:
        return read_token(name, directory)
    except GuestError as e:
        raise SystemExit(str(e))


class RelayError(GuestError):
    """A line the room did not answer. `status` is the HTTP status when the room refused it, else None."""

    def __init__(self, why, status=None):
        super().__init__(why)
        self.status = status


def post(line, name, token, endpoint, room_id=None):
    """One request line -> the room's answer text (None for a 202 notification), or raises RelayError carrying why and the status.
    G81 Track D: the guest's token is sent only after the port proved it is room `room_id` and holds the guest's credential, on the
    connection the token then travels (attest.GUEST_CALL). With no room id nothing is sent: the room's own id is what the proof binds."""
    if not (isinstance(room_id, str) and registry.ID.fullmatch(room_id)):
        raise RelayError("no room id was given, so the guest token was not sent")
    try:
        where = urllib.parse.urlsplit(local_http.check(endpoint))      # attest dials 127.0.0.1:<port> itself, so the host is judged here
        port = where.port
    except ValueError as e:                                            # local_http.BadRoomURL is one
        raise RelayError(f"the room's address was refused, nothing sent: {e}") from None
    try:
        status, raw = attest.request(
            port, token=attest.derive(token), direction=attest.GUEST_CALL, sender=name, recipient=room_id, prove_path=PROVE_PATH,
            extra={"guest": name}, method="POST", path=where.path, body=line.encode("utf-8"), timeout=TIMEOUT_S, answer_cap=REPLY_CAP + 1,
            headers={"Content-Type": "application/json", "X-Room-Guest": name, "Authorization": f"Bearer {token}"})
    except attest.ProofRefused as e:
        raise RelayError(f"the guest token was not sent: {e}") from None
    except attest.NotSent as e:
        raise RelayError(f"the room is not reachable, nothing sent: {e.cause}") from None
    except attest.MaybeSent as e:
        raise RelayError(f"the request had begun to leave and the room's answer was lost; it may have been acted on: {e.cause}") from None
    if len(raw) > REPLY_CAP:
        raise RelayError(f"the room's answer is over {REPLY_CAP} bytes and was not shown")
    if not 200 <= status < 300:
        raise RelayError(f"the room refused it ({status}): {raw[:300].decode('utf-8', 'replace')}", status)
    try:
        return raw.decode("utf-8").strip() or None
    except UnicodeDecodeError as e:
        raise RelayError(f"the room's answer could not be read: {e}") from None


def relay(line, name, token, endpoint, room_id=None):
    """One request line -> the line to print, or None for a notification the room answered with 202."""
    try:
        return post(line, name, token, endpoint, room_id)
    except RelayError as e:
        why = str(e)
    try:
        msg = json.loads(line)
        mid = msg.get("id") if isinstance(msg, dict) else None
    except ValueError:
        mid = None
    if mid is None:
        return None                          # a notification, or a line that was not JSON: nobody is waiting on an answer
    return json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": why}})


def main(argv=None, stdin=None, stdout=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or not guests.NAME_RE.fullmatch(argv[0]):
        raise SystemExit("usage: python -m room.guest <guest name>")
    endpoint, token_dir = connection()
    room_id = os.environ["ROOM_ID"]                           # connection() has just refused a missing one
    name, token = argv[0], token_of(argv[0], token_dir)
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for stream in (stdin, stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")          # Windows defaults to cp1252; the room and the apps speak UTF-8
    for line in stdin:
        if not line.strip():
            continue
        out = relay(line, name, token, endpoint, room_id)
        if out is not None:
            stdout.write(out + "\n")
            stdout.flush()


if __name__ == "__main__":
    main()
