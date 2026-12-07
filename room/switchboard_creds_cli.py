"""The operator's credential command: `python -m room.switchboard_creds_cli issue-room <id> | issue-deliver <id> [--despite-blockers]`.

the owner's own repair for a pair the Steward left inconsistent (the Steward issues credentials itself, `ensure_fleet`). It lives apart from
room.switchboard_creds because it needs the switchboard's fleet probe, and the credential store is a leaf no switchboard code may be
imported into (test_switchboard_rooms pins it). It prints a receipt naming the room and never a token. Refused unless stdin and
stdout are both a terminal, so a seat's captured shell never runs it, and rules.toml denies any chair the command.

It judges the same fleet rows and `fleet_blockers` rules automatic issuance does and prints every blocker by room and reason. With no
host it cannot earn the builtin Steward's `owned`, so while the Steward runs every run names that one blocker and needs the flag.
`--despite-blockers` lifts only a room up but unfenced, the builtin's ownership and a proved-stopped target: it is echoed, and a line is
appended to `issue_cli.log` and fsynced BEFORE anything is issued (a failed write refuses). A failure to assess, an error row, an
unproved down room, a collision, an unregistered id and every `Store._issue` refusal stand with or without the flag.
"""
import os
import sys
import time

from . import switchboard
from .switchboard_creds import CredentialError, Store

DESPITE = "--despite-blockers"
AUDIT_LOG = "issue_cli.log"         # in the credential root the fence keeps chairs out of; one nonsecret line per override attempt


def main(argv=None, stdin=None, stdout=None, stderr=None, store=None, rows=None):
    """`store` and `rows` (a callable returning the fleet rows) are for tests. -> the exit code."""
    argv = sys.argv[1:] if argv is None else argv
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    usage = f"usage: python -m room.switchboard_creds_cli issue-room <room id> [{DESPITE}] | issue-deliver <room id> [{DESPITE}]"
    if len(argv) not in (2, 3) or argv[0] not in ("issue-room", "issue-deliver") or argv[1].startswith("-") \
            or (len(argv) == 3 and argv[2] != DESPITE):
        stderr.write(usage + "\n")
        return 2
    if not (stdin.isatty() and stdout.isatty()):
        stderr.write("refused: run this in your own terminal; a token is never given to a captured or piped session\n")
        return 2
    command, room_id, despite = argv[0], argv[1], len(argv) == 3
    store = Store() if store is None else store
    try:                                              # a failure to assess is never overridable: no invented clean list
        ids, items, excluded = store.assess(rows() if callable(rows) else switchboard.fleet_rows())
    except Exception as error:                        # noqa: BLE001
        stderr.write(f"refused: could not assess the fleet ({type(error).__name__}: {error}); nothing issued\n")
        return 1
    if room_id in excluded:
        items.append((f"{room_id} is not up and fenced (stopped: {excluded[room_id]})", True))
    elif room_id not in ids:
        items.append((f"{room_id} is not a registered room", False))
    for text, soft in items:
        stderr.write(f"{'blocked' if soft else 'cannot be overridden'}: {text}\n")
    if any(not soft for _, soft in items):
        stderr.write(f"refused: {sum(1 for _, soft in items if not soft)} blocker(s) that {DESPITE} does not lift; nothing issued\n")
        return 1
    if items and not despite:
        stderr.write(f"refused: {len(items)} blocker(s); nothing issued. To issue anyway, pass {DESPITE}.\n")
        return 1
    if despite:
        line = f"OVERRIDE ATTEMPT {time.strftime('%Y-%m-%d %H:%M:%S %z')} {command} {room_id} despite: " \
               + ("; ".join(text for text, _ in items) or "(none)")
        stderr.write(line.replace("OVERRIDE ATTEMPT", f"OVERRIDE {DESPITE}:", 1) + "\n")
        try:                                          # the intent is on disk before anything is issued; a failed write refuses
            store.root.mkdir(parents=True, exist_ok=True)
            with open(store.root / AUDIT_LOG, "a", encoding="utf-8") as log:
                log.write(line + "\n")
                log.flush()
                os.fsync(log.fileno())
        except OSError as error:
            stderr.write(f"refused: the override could not be recorded ({type(error).__name__}); nothing issued\n")
            return 1
    try:
        if command == "issue-room":
            store.issue_room(room_id)
        else:
            store.issue_deliver(room_id)
    except CredentialError as error:
        stderr.write(f"refused: {error}\n")
        return 1
    stderr.write(f"issued {'room' if command == 'issue-room' else 'delivery'} token for {room_id}"
                 + (f" (despite {len(items)} blocker(s))" if despite else "") + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
