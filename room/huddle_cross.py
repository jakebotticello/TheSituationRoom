"""The cross-room huddle (orch#140 S3, owner room:632223; REV 632902; orch 632937): the owner's one message to the Steward OC, the ticked
local seats and the one OC of each ticked room. It runs on the Steward room only.

    resolve(room_id)            -> (`chair@tag`, None) | (None, reason): the room's ONE current OC holder, read from its brief now
    send(log, store, arc, body, rooms, cap)
                                one local post, then one letter per resolvable room, each sent as the owner -> the send record
    group_of(event)             -> the huddle id of a marked inbound reply from a recorded participant, else None
    threads(log, arc)           the newest sends with their grouped replies, read from the log (GET /api/huddle/cross)

A letter carries only {delivery_id, dest_tag, from, to, body}, so the huddle id travels as the first body line (huddle.marker). Every
refusal is by name and per room: a room whose OC cannot be told is refused, the others still go. A send is recorded in
state/huddle_rooms.json BEFORE the post and the letters, so a crash leaves a room "pending": its outcome is not settled and the letter MAY
have gone, which is not proof it did not. The states are letters_out's own (queued, unconfirmed, not queued) plus "refused" (and the
unsettled "pending"); nothing here ever says delivered.
"""
import time

from . import config, db, huddle, jsonstore, letters_out, registry, roomconfig, steward_link

PATH = config.STATE / "huddle_rooms.json"
KEEP = 200                                          # send records kept, newest first by creation
THREADS = 20                                        # sends the cockpit lists
REPLIES = 500                                       # letters one read of their replies returns at most
OPEN_S = 30 * 60                                    # how long after a send an unmarked reply from its recorded OC still counts as its turn


def resolve(room_id, call=None):
    """-> (address, None) or (None, reason). The address is `<OC chair>@<tag>`, from the room's brief at this moment (never cached): a
    failed call, a brief that cannot name exactly one OC, or a room with no row is a reason in words, never a guess. The room answers
    {"receipt": {"id", "logged"}, "data": <brief>} (server._steward_export): the receipt id must echo the one sent, and the OC is
    data["oc"]."""
    try:
        tag = registry.tag_of(registry.get(room_id))
    except (KeyError, registry.RegistryError):
        return None, "not a registered room"
    try:
        status, answer, sent = (call or steward_link.call)(room_id, "brief")
    except steward_link.StewardLinkError as exc:
        return None, f"its brief is unavailable ({exc.kind})"
    if status != 200 or not isinstance(answer, dict):
        return None, f"its brief is unavailable (HTTP {status})"
    receipt, brief = answer.get("receipt"), answer.get("data")
    if not (isinstance(receipt, dict) and receipt.get("id") == sent):
        return None, "its brief did not echo the receipt id, so it is not trusted"
    oc = brief.get("oc") if isinstance(brief, dict) else None
    if not isinstance(oc, dict):
        return None, "its brief has no OC section"
    if oc.get("unknown"):
        return None, f"its brief says: {str(oc['unknown'])[:80]}"
    chair = oc.get("chair")
    if not (isinstance(chair, str) and roomconfig.CHAIR_ID.fullmatch(chair)):
        return None, "its brief names no OC chair"
    return f"{chair}@{tag}", None


def steward_oc(arc):
    """The Steward room's own one OC holder, which is always in a cross-room huddle. Refused by name unless exactly one."""
    holders = sorted(roomconfig.current().holders("OC", arc))
    if len(holders) != 1:
        raise huddle.HuddleError(f"huddle: the {arc} room has {'no OC holder' if not holders else 'more than one OC holder'}, so a "
                                 "cross-room huddle has no local member to post to")
    return holders[0]


def _record(path, record):
    def add(table):
        sends = table.setdefault("sends", {})
        sends[record["id"]] = record
        for old in sorted(sends, key=lambda k: sends[k].get("created", 0))[:-KEEP]:
            del sends[old]
    jsonstore.update(path, add)


def _set_post(path, huddle_id, rowid):
    """The log rowid of the send's local post: the floor of the bounded read that finds its replies (threads)."""
    def apply(table):
        table.get("sends", {}).get(huddle_id, {})["post"] = rowid
    jsonstore.update(path, apply)


def _settle_row(path, huddle_id, address, **fields):
    def apply(table):
        for row in table.get("sends", {}).get(huddle_id, {}).get("rooms", []):
            if row.get("address") == address:
                row.update(fields)
    jsonstore.update(path, apply)


def send(log, store, arc, body, rooms, cap, resolver=None, path=None, clock=time.time):
    """-> {id, local, rooms: [{room, address, state, reason?, delivery_id?}]}. Raises HuddleError, with nothing recorded, when letters are
    off, no room is ticked, the body is empty, the Steward OC is not exactly one, no ticked room resolves, or the marker plus the
    body exceed `cap` (the receiving room's body cap)."""
    path, resolver = path or PATH, resolver or resolve
    if not config.LETTERS_OUT:
        raise huddle.HuddleError("huddle: letters to other rooms are switched off on this room (flags.json letters_out)")
    ticked = list(dict.fromkeys(r for r in rooms if isinstance(r, str)))
    if not ticked:
        raise huddle.HuddleError("huddle: no room is ticked, so there is no cross-room huddle to send to")
    if not isinstance(body, str) or not body.strip():
        raise huddle.HuddleError("huddle: the message is empty")
    oc = steward_oc(arc)
    rows = []
    for room_id in ticked:
        address, reason = resolver(room_id)
        rows.append({"room": room_id, "address": address, "state": "pending" if address else "refused", **({"reason": reason} if reason else {})})
    sendable = [row for row in rows if row["address"]]
    if not sendable:
        raise huddle.HuddleError("huddle: no ticked room can be reached: " + "; ".join(f"{row['room']} ({row['reason']})" for row in rows))
    local = list(dict.fromkeys([*huddle.members(arc), oc]))
    huddle_id = huddle.new_id()
    line = huddle.marker(huddle_id, ["jake", *local, *(row["address"] for row in sendable)], f"{oc}@{config.ROOM_TAG}")
    size = len((line + body).encode("utf-8"))      # the cap is bytes: a receiving room checks the encoded text
    if size > cap:
        raise huddle.HuddleError(f"huddle: the message and its {len(line.encode('utf-8'))}-byte marker line come to {size} bytes, over the "
                                 f"{cap}-byte limit a room accepts")
    text = line + body
    _record(path, {"id": huddle_id, "arc": arc, "created": clock(), "local": local, "reply": oc, "rooms": rows})
    post = db.record(log, store, frm="jake", to=local, kind="say", arc=arc, body=text, meta={"huddle": True, "huddle_cross": huddle_id})
    _set_post(path, huddle_id, post["source"]["rowid"])
    for row in sendable:
        match = roomconfig.QUALIFIED_ADDRESS.fullmatch(row["address"])
        if match is None or match.group(2) == config.ROOM_TAG:
            row.update(state="refused", reason="that address is this room's own")
        else:
            try:
                echo = letters_out.send(log, store, "jake", arc, letters_out.Target(row["address"], *match.groups()), text, [], as_jake=True)
                row.update(state=echo["letter"]["state"], delivery_id=echo["letter"]["delivery_id"],
                           **({"reason": echo["letter"]["error"]} if echo["letter"].get("error") else {}))
            except letters_out.Refusal as exc:
                row.update(state="refused", reason=str(exc)[:200])
        _settle_row(path, huddle_id, row["address"], **{k: v for k, v in row.items() if k in ("state", "reason", "delivery_id")})
    return {"id": huddle_id, "local": local, "rooms": rows}


def _addresses(record):
    return {row.get("address") for row in record.get("rooms", []) if row.get("address")}


def _group(event, sends):
    """The huddle id of a reply: its marker's id, or the `huddle_cross` id letters_in stamped on an unmarked one, when that send was
    recorded here and the event's full sender is the OC address recorded for it."""
    meta = event.get("meta") if isinstance(event, dict) else None
    if not isinstance(meta, dict) or meta.get("via") != "switchboard":
        return None
    found = huddle.parse_marker(event.get("body"))
    huddle_id = found[0] if found else meta.get("huddle_cross")
    record = sends.get(huddle_id) if isinstance(huddle_id, str) else None
    if not isinstance(record, dict):
        return None
    return huddle_id if event.get("from") in _addresses(record) else None


def group_of(event, path=None):
    """-> the huddle id when `event` is an inbound switchboard reply that opens with a marker of a send this room recorded AND its full
    attested sender `chair@tag` is the OC address recorded for that send, else None (it stays ordinary mail). The tag alone is not
    enough: another chair of a participating room must not join the owner's huddle."""
    return _group(event, jsonstore.load(path or PATH).get("sends", {}))


def classify(event, path=None, now=time.time):
    """-> the huddle id when `event` (an inbound letter: from `chair@tag`, to, body, meta.via) is a turn of a cross-room huddle, else None.
    A marked reply is group_of's alone. A reply with NO marker (a replier that cited no letter, letters_out._echo) counts only from the exact
    OC address recorded for a send made within OPEN_S, to that send's reply chair (the Steward OC it named in the marker); the newest
    such send wins. Anything else stays ordinary mail."""
    sends = jsonstore.load(path or PATH).get("sends", {})
    marked = _group(event, sends)
    if marked or not isinstance(event, dict) or (event.get("meta") or {}).get("via") != "switchboard" or huddle.parse_marker(event.get("body")):
        return marked                       # a marker that failed group_of's exact check (unknown id, another send's) is ordinary mail, never a fallback
    to = {roomconfig.resolve_address(address) for address in event.get("to") or [] if isinstance(address, str)}
    for record in sorted((r for r in sends.values() if isinstance(r, dict)), key=lambda r: r.get("created", 0), reverse=True):
        if now() - record.get("created", 0) > OPEN_S:
            break
        if event.get("from") in _addresses(record) and record.get("reply") in to:
            return record["id"]
    return None


def threads(log, arc, path=None, limit=THREADS):
    """-> the newest `limit` sends of `arc`, newest first, each its record plus `replies`: the inbound letters group_of ties to it,
    oldest first. The replies are read from the log (one rowid range after the oldest of these sends' posts, at most REPLIES rows), not
    from the live store, so the store's mail trim cannot make a recent send look unanswered. A send whose post was never recorded has
    sent no letter and has no replies."""
    sends = jsonstore.load(path or PATH).get("sends", {})
    mine = sorted((s for s in sends.values() if isinstance(s, dict) and s.get("arc") == arc), key=lambda s: s.get("created", 0), reverse=True)[:limit]
    out = {s["id"]: {**s, "replies": []} for s in mine}
    floors = [s["post"] for s in mine if isinstance(s.get("post"), int)]
    for event in log.switchboard_huddle_replies(arc, min(floors), REPLIES) if floors else []:
        huddle_id = _group(event, sends)
        if huddle_id in out:
            out[huddle_id]["replies"].append(event)
    return [out[s["id"]] for s in mine]
