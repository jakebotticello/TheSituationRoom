"""The transactional room-local `say` (step 2, landing 1).

    say_command(log, store, ...)  -> (event, replayed)

One `Log.transact` writes the command row, the event and one outbox intent per distinct address in `to` (a role or `room` stays symbolic, never expanded to chairs), then commits once; the event is
published into the live stream only after the commit. An explicit `command_id` makes a retry safe: the same id with the same
normalized inputs returns the first event and writes nothing, the same id with other inputs raises CommandConflict before any
write. A say without a command_id is a fresh command every time (only a client that sends an id is deduped).

The outbox records INTENT. The legacy hook stays the only dispatcher: nothing here delivers, acks or marks anything read.
The caller (room/mcp.py `_say`) admits this path only for a say with no relay file, no skipped mirror, no phone address and
no boot ack, so there is no external effect to duplicate and none to lose between the commit and the publish."""
import hashlib
import json
import uuid

from . import db


class CommandConflict(ValueError):
    """The same command_id arrived with different normalized inputs."""


def payload_hash(principal, arc, kind, to, refs, body, huddle):
    """sha256 of the canonical JSON of the command's normalized inputs, taken BEFORE the room's own stamps (the capped-say and
    huddle prefixes), so a retry hashes the same. `to` is the resolved recipient list in order."""
    canon = json.dumps({"principal": principal, "arc": arc, "kind": kind, "to": list(to), "refs": list(refs),
                        "body": body, "huddle": bool(huddle)}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def say_command(log, store, *, principal, arc, kind, to, refs, body, stamped_body, huddle=False, meta=None,
                command_id=None, generation=None):
    """-> (event, replayed). `body` is the caller's raw body argument (hashed); `stamped_body` is what the room records."""
    if not isinstance(to, (list, tuple)):
        raise TypeError("say_command: `to` is a list of addresses, not a string")
    to = list(to)
    digest = payload_hash(principal, arc, kind, to, refs, body, huddle)
    cid = f"{principal}:{command_id}" if command_id else uuid.uuid4().hex        # one chair's id never meets another's
    body_sha = hashlib.sha256(stamped_body.encode("utf-8")).hexdigest()
    deliver_pending(log, store)

    def work(tx):
        if command_id:
            # The scoped key first; then a row 88171f5 stored under the raw id, replayed only for the chair that made it.
            hit = tx.query("SELECT payload_sha256, event_rowid, generation FROM commands"
                           " WHERE command_id = ? OR (command_id = ? AND principal = ?) ORDER BY command_id = ? DESC",
                           (cid, command_id, principal, cid))
            if hit:
                if hit[0][2] != generation:                 # a successor never gets its predecessor's event back as its own
                    raise CommandConflict(f"command {cid!r} belongs to another generation")
                if hit[0][0] != digest:
                    raise CommandConflict(f"command {cid!r} was already used with different inputs")
                return None, hit[0][1]
        ev = tx.event(frm=principal, to=to, kind=kind, body=stamped_body, arc=arc, refs=refs, meta=meta)
        rowid = ev["source"]["rowid"]
        tx.run("INSERT INTO commands(command_id, principal, recipient_json, generation, epoch, payload_sha256, status,"
               " event_rowid) VALUES (?,?,?,?,?,?,?,?)",
               (cid, principal, json.dumps(list(to)), generation, None, digest, "committed", rowid))
        for recipient in dict.fromkeys(to):
            tx.run("INSERT INTO delivery_outbox(command_id, event_rowid, recipient, generation, epoch, body_sha256)"
                   " VALUES (?,?,?,?,?,?)", (cid, rowid, recipient, generation, None, body_sha))
        return ev, rowid

    ev, rowid = log.transact(work)
    if ev is None:                                          # a replay: the first result, rebuilt from the committed event row
        return log.get(rowid), True
    db.publish(log, store, ev)
    return ev, False


def deliver_pending(log, store):
    """The owner of `db.catch_up`, with two callers: every command runs it first, and the daemon's 3-second board pass runs
    it idle, so a row whose publish failed reaches the stream with no restart and no further say. The empty check is an
    in-memory set test. A failure here is recorded and never fails the caller."""
    if not log.pending:
        return
    try:
        db.catch_up(log, store)
    except Exception as e:                                 # noqa: BLE001: recovery of a notification must not block a say
        store.set_error("publish", f"catch_up failed: {type(e).__name__}: {e}")
