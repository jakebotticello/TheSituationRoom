"""Relay-file writes: the owner's broadcast and Desk answer, and a room chair's words through the file
bridge (bridge.py), each as a relay file. The author is a parameter because both kinds number the
same way, per author.

    <arc>\\inbox\\from_jake_to_<target>_<nnn>.md        the owner: three digits, as their console writes
    <arc>\\inbox\\from_<chair>_to_<target>_<n>.md       a room chair: unpadded, as seats write

Sequence = highest `from_<author>_` on disk across ALL folders of the arc, plus one, per author. The file is
claimed with os.open(O_CREAT | O_EXCL) and written whole in one call; a collision moves to the
next number, up to WRITE_RETRIES. The clock is read at write time. Nothing else is written
anywhere in the relay tree: no markers, no cursor, no log.
"""
import contextlib
import os
import re

from . import config, db, roomconfig, roster
from .desk import ASK_FILE_RE, answered as first_answer, approvable, ask_files, parse_ask    # desk_answer has its own `answered`

TOKEN_RE = re.compile(rf"^{roomconfig.CHAIR}$")
ARC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
def name_re(author):
    """THE grammar of a relay filename by `author`: group 1 the recipient, group 2 the number. The
    recipient is greedy and the number is the LAST `_<digits>`, so `from_jake_to_oc_out_9.md` is to
    `oc_out`, never to `oc`. Every reader of these names goes through this one regex."""
    return re.compile(rf"^from_{re.escape(author)}_to_([A-Za-z0-9][A-Za-z0-9_-]*)_([0-9]+)\.md$", re.I)


JAKE_RE = name_re("jake")
BROADCAST_KINDS = ("report", "priority")
ANSWER_DISPOSITIONS = ("done", "deferred", "withdrawn")


class RoomError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


def arc_dir(arc):
    if not isinstance(arc, str) or not ARC_RE.match(arc):
        raise RoomError(400, f"bad arc name: {arc!r}")
    if config.RELAY_ROOT is None:
        raise RoomError(404, "no relay tree is set (ROOM_RELAY_ROOT), so no arc has an inbox")
    d = os.path.join(str(config.RELAY_ROOT), arc)
    if not os.path.isdir(os.path.join(d, "inbox")):
        raise RoomError(404, f"arc has no inbox: {d}")
    return d


def author_files(d, author):
    """[(number, filename, recipient)] for every from_<author>_ file in the arc, across ALL folders."""
    rx = JAKE_RE if author == "jake" else name_re(author)
    out = []
    for folder in config.RELAY_FOLDERS:
        fdir = os.path.join(d, folder)
        if not os.path.isdir(fdir):
            continue
        for name in os.listdir(fdir):
            m = rx.match(name)
            if m:
                out.append((int(m.group(2)), name, m.group(1)))
    return out


def jake_files(d):
    """[(number, filename, recipient)] for every from_jake_ file in the arc, across ALL folders."""
    return author_files(d, "jake")


def _supersede_targets(d, writable):
    """-> (supersede_target, supersede_targets) for one arc folder, read from disk."""
    files = jake_files(d) if writable else []                    # each arc's folders read ONCE per pass
    targets = {}
    for _, _, rcpt in files:
        if rcpt not in targets:
            targets[rcpt] = supersede_target(d, rcpt, files)
    return (targets.get("all") if writable else None), targets


def annotate_arcs(arcs, root, lock=None):
    """Stamp each /api/state arcs[] row with `supersede_target` (for `all`) and `supersede_targets`
    ({recipient: file}), by the SAME resolver the write uses.

    The page shows these as the preview of what a supersede will retire, `broadcast()` resolves it
    again at write time, and because both call supersede_target() they cannot disagree. An arc with
    no inbox cannot take a write, so it has no targets.

    With a `lock` (the relay pass passes the Store's), the disk is read with it NOT held: the lock covers only the snapshot of
    each row's inputs (arc, writable) and, at the end, setting both fields of every row together, so /api/state never shows
    half a row. A row replaced or dropped meanwhile takes a harmless write to a dict nobody holds, and one added meanwhile has
    no preview until the next pass; a raise in the disk step leaves every row as it was. With none, the call is as it always was.
    """
    held = lock if lock is not None else contextlib.nullcontext()
    with held:
        rows = [(row, row["arc"], bool(row.get("writable"))) for row in arcs]
    found = [(row, *_supersede_targets(os.path.join(str(root), arc), writable)) for row, arc, writable in rows]
    with held:
        for row, target, targets in found:
            row["supersede_target"], row["supersede_targets"] = target, targets
    return arcs


def jake_numbers(d):
    return [n for n, _, _ in jake_files(d)]


def supersede_target(d, recipient="all", files=None):
    """The filename a `supersedes` to `recipient` retires, resolved FROM DISK. None when there is none.

    🔴 ONLY the owner's newest `from_jake_to_<recipient>_<n>.md`. A broadcast retires only a broadcast; a
    message to one seat retires only the owner's newest message to THAT seat. Neither ever retires a file
    to anyone else: a seat honouring the header would drop the owner's words to it with nothing in the
    file to say so.

    Disk is the authority: the page shows this same function's answer as a preview (/api/state
    arcs[].supersede_target), and between painting it and Send another file may land. Whatever is
    newest at write time is what gets retired, and the response names it.
    """
    mine = [(n, name) for n, name, rcpt in (jake_files(d) if files is None else files)
            if rcpt.lower() == recipient.lower()]
    return max(mine)[1] if mine else None


def stamp():
    """The header time, read off the clock now: '2026-09-20 20:18:42 ET   [WH clock]'."""
    return config.wh_stamp()


def publish(d, recipient, data, author="jake"):
    """Exclusive-create the next from_<author>_to_<recipient>_<n>.md in d\\inbox. Returns (path, n).
    the owner's numbers are three digits, as their console writes them; a seat's are unpadded."""
    if not TOKEN_RE.match(author or ""):
        raise RoomError(400, f"bad author: {author!r}")
    numbers = lambda: [n for n, _, _ in author_files(d, author)]
    width = 3 if author == "jake" else 0
    n = max(numbers(), default=0) + 1
    for _ in range(config.WRITE_RETRIES):
        path = os.path.join(d, "inbox", f"from_{author}_to_{recipient}_{n:0{width}d}.md")
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0))
        except FileExistsError:
            n += 1
            continue
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        if numbers().count(n) > 1:            # same number, another spelling (padded, other recipient)
            os.unlink(path)
            n += 1
            continue
        return path, n
    raise RoomError(409, f"could not claim a from_{author}_ number after {config.WRITE_RETRIES} tries")


def _only_keys(payload, allowed, what):
    """🔴 REFUSE any key this version does not handle.

    A silently ignored key is a page running ahead of the daemon: the caller ticks a box, gets a
    200 and a filename back, and the thing it asked for never happened with nothing said. That is
    how `supersedes: true` was accepted and dropped. Refusing names the gap on the first try.
    """
    if not isinstance(payload, dict):
        raise RoomError(400, f"{what} body must be a JSON object")
    unknown = sorted(set(payload) - set(allowed))
    if unknown:
        raise RoomError(400, f"{what} does not handle {unknown}; this daemon accepts {sorted(allowed)}")


def _to_guests(out, guests, arc, target, kind, body, ref):
    """oc#224: the owner's broadcast to "all" on the room's own arc also reaches each live guest as directed mail, which is the only
    mail a guest reads. The answer gains `guests` {sent, failed}: a guest the write missed is named, never hidden."""
    if guests is not None and target == "all" and (arc or config.ROOM_ARC) == config.ROOM_ARC:
        out["guests"] = guests.fan_out("order" if kind == "priority" else "say", body, [ref])
    return out


def _refuse_unknown_target(arc, target, seating, guests):
    """P37-4 #1: a broadcast is refused by name when nobody on `arc` can receive it. Recipients: the room's configured chairs
    (the room arc only; the same check /api/say makes), a live guest, and, with the bridge on, a relay instance declared on
    that arc. `all` needs at least one of them. Declarations that will not read leave the relay set empty and say so."""
    arc = arc or config.ROOM_ARC
    chairs = list(seating.chairs) if arc == config.ROOM_ARC else []
    on_arc = arc == config.ROOM_ARC
    live = [n for n in sorted(guests.names()) if guests.live(n)] if guests is not None and on_arc else []
    relay, note = [], ""
    if config.BRIDGE_ENABLED:
        try:
            relay = sorted({d["instance"] for d in roster.load_declarations().values()
                            if d.get("arc") == arc and d.get("instance")})
        except (OSError, ValueError):
            note = " (the relay declarations will not read)"
    known = on_arc and seating.configured(target) or target in live or target in relay
    if target == "all":
        if not (chairs or live or relay):
            raise RoomError(400, f"nobody on {arc} can receive a broadcast to all{note}")
    elif not known:
        raise RoomError(400, f"{target!r} is not a seat on {arc}; chairs {chairs}, guests {live}, relay {relay}{note}")


def broadcast(payload, store=None, log=None, guests=None, seating=None):
    """POST /api/broadcast {arc, target:"all"|"<instance>", kind:"report"|"priority", body,
    supersedes?: true} -> {path, filename, seq, supersedes: <filename>|null}.

    The bridge off (config.BRIDGE_ENABLED): no relay file. The owner's words are a ROOM event from jake, to `room` for
    "all" or to the target, `priority` an order and anything else a say -> {room, seq, to, kind, filename: None}.
    `guests` (Guests): a broadcast to "all" also lands as one directed event per live guest (`_to_guests`)."""
    _only_keys(payload, ("arc", "target", "kind", "body", "supersedes"), "/api/broadcast")
    arc, target, kind, body = payload.get("arc"), payload.get("target", "all"), payload.get("kind", "report"), payload.get("body")
    supersedes = payload.get("supersedes", False)
    if not isinstance(supersedes, bool):
        raise RoomError(400, f"supersedes must be true or false, got {supersedes!r}")
    if not isinstance(target, str) or not TOKEN_RE.match(target):
        raise RoomError(400, f"bad target: {target!r}")
    if seating is not None:                      # the live route always passes it; None is for the file-only tests
        _refuse_unknown_target(arc, target, seating, guests)
    if kind not in BROADCAST_KINDS:
        raise RoomError(400, f"kind must be one of {BROADCAST_KINDS}, got {kind!r}")
    if not isinstance(body, str) or not body.strip():
        raise RoomError(400, "body is empty")
    if len(body.encode("utf-8")) > config.BODY_MAX_BYTES:
        raise RoomError(413, f"body over {config.BODY_MAX_BYTES // 1024} KB")
    if not config.BRIDGE_ENABLED:
        if supersedes:
            raise RoomError(400, "nothing to supersede: the bridge is off, so there is no relay file to supersede; "
                                 "send the correction as a new message")
        if store is None or log is None:
            raise RoomError(503, "the bridge is off and this daemon has no room log wired to /api/broadcast")
        ev = db.record(log, store, frm="jake", to=["room" if target == "all" else target],
                       kind="order" if kind == "priority" else "say", arc=arc or config.ROOM_ARC, body=body.strip())
        with store.lock:
            seq = store.events[ev["id"]]["seq"]
        return _to_guests({"room": ev["id"], "seq": seq, "to": ev["to"], "kind": ev["kind"], "path": None, "filename": None,
                           "supersedes": None}, guests, arc, target, kind, body.strip(), ev["id"])
    d = arc_dir(arc)
    # Resolved from disk BEFORE our own file exists, or the newest would be us.
    target_file = None
    if supersedes:
        target_file = supersede_target(d, target)
        if target_file is None:
            raise RoomError(400, f"nothing to supersede: no from_jake_to_{target}_ file exists in {arc}")
    text = ("---\n"
            "relay-origin: jake\n"
            "relay-session: the owner, via TSaR cockpit\n"
            f"relay-written-at: {stamp()}\n"
            f"relay-kind: {kind}\n"
            + (f"relay-supersedes: {target_file}\n" if target_file else "")
            + "---\n\n" + body.strip() + "\n")
    path, n = publish(d, target, text.encode("utf-8"))
    name = os.path.basename(path)
    if store is not None and log is not None:
        # The room chairs' copy of the owner's words is this event, recorded from the cockpit-authenticated route; the file is
        # only its relay twin (meta.relay_files), for relay seats. A relay file claiming to be the owner's, with no such event
        # behind it, is never delivered to a chair as his (bridge.enqueue; R1).
        try:
            db.record(log, store, frm="jake", to=["room" if target == "all" else target],
                      kind="order" if kind == "priority" else "say", arc=arc or config.ROOM_ARC, body=body.strip(),
                      meta={"relay_files": [name]})
        except Exception as e:                                    # noqa: BLE001: named, never blessed through the file
            raise RoomError(500, f"partial: the relay file {name} was written but its room event was not recorded "
                                 f"({type(e).__name__}); room chairs will not receive it as the owner's") from e
    return _to_guests({"path": path, "filename": name, "seq": n, "supersedes": target_file},
                      guests, arc, target, kind, body.strip(), f"relay:{arc}/{name}")


def _answer_file(ask_file, items, answered):
    """Today's relay answer file for an ask that stands for a relay file (`<arc>/<file>`): relay seats and the old
    console read it (Phase 4 row 6). -> the published `<arc>/<name>`."""
    arc, name = ask_file.split("/", 1)
    author = ASK_FILE_RE.match(name).group(1)
    blocks = [f"\n## {ask_file}#{tag} · {disp}\n> {tag}: {items[tag]['text']}\n" + (f"\n{text.strip()}\n" if text.strip() else "")
              for tag, disp, text in answered]
    text = ("---\n"
            "relay-origin: jake\n"
            "relay-session: the owner, via TSaR cockpit Decision Desk\n"
            f"relay-written-at: {stamp()}\n"
            "relay-kind: answer\n"
            f"relay-answers: {', '.join(f'{ask_file}#{tag}' for tag, _, _ in answered)}\n"
            "---\n" + "".join(blocks))
    if len(text.encode("utf-8")) > config.BODY_MAX_BYTES:
        raise RoomError(413, f"answer over {config.BODY_MAX_BYTES // 1024} KB")
    out_path, _ = publish(arc_dir(arc), author, text.encode("utf-8"))
    return f"{arc}/{os.path.basename(out_path)}"


def desk_answer(payload, store, log):
    """POST /api/desk/answer {ask: "room:N", answers:[{tag, disposition:done|deferred|withdrawn, text}]} (approve|deny only, on a delete request or prune rule;
    answered, with text exactly one of the item's parsed options, on any other ask: the card's option buttons, P46-15).

    the owner answers items of an ask in the ROOM LOG (Phase 4 row 3): one `answer` event per item, to the asker, refs the
    ask, `meta.tag`. An ask that stands for a relay file (a relay seat's, or a chair's mirror) also gets today's
    relay answer file, written FIRST so a failed write records nothing, and named by every answer event."""
    _only_keys(payload, ("ask", "answers"), "/api/desk/answer")
    ask_id, answers = payload.get("ask"), payload.get("answers")
    ask = store.get(ask_id) if isinstance(ask_id, str) else None       # no outer store.lock: an evicted ask is read from SQLite
    prior = log.answers_of(ask_id) if isinstance(ask_id, str) else []
    if ask and any((ask.get("meta") or {}).get(key) for key in ("push_approval",)):
        raise RoomError(400, "push approvals require the dedicated cockpit handler")
    if not ask or (ask.get("source") or {}).get("type") != "room" or ask.get("kind") != "ask" \
            or "jake" not in (ask.get("to") or []):
        raise RoomError(404, f"{ask_id!r} is not an ask to jake in the room log")
    items = {it["tag"]: it for it in parse_ask(ask.get("body") or "")[0]}
    if not isinstance(answers, list) or not answers:
        raise RoomError(400, "answers is empty")
    seen, answered = set(), []
    for a in answers:
        if not isinstance(a, dict):
            raise RoomError(400, "an answer is not an object")
        tag, disp, text = a.get("tag"), a.get("disposition"), a.get("text") or ""
        if tag not in items:
            raise RoomError(400, f"{ask_id} has no item {tag!r}; it has {sorted(items)}")
        if tag in seen:
            raise RoomError(400, f"item {tag} answered twice in one send")
        if first_answer(prior, ask, tag):                    # desk.answered: the Desk's own reading (oc#87)
            raise RoomError(409, f"{ask_id} item {tag} is already answered")
        seen.add(tag)
        # P45-4: approve only on the room's own delete asks. P45-6: there the answer is approve or deny and nothing else,
        # so a stray done (a thumbs-up, a ticked box) cannot decline a delete request; refused before anything is recorded.
        allowed = ("approve", "deny") if approvable(ask) else ANSWER_DISPOSITIONS
        if not isinstance(text, str):
            raise RoomError(400, f"text for {tag} must be a string")
        if disp == "answered" and not approvable(ask):      # P46-15: a card button posts one of the item's own parsed options, verbatim; an approvable ask never takes it
            if text not in items[tag]["options"]:
                raise RoomError(400, f"reply for {tag} must be exactly one of its options {items[tag]['options']}, got {text!r}")
        elif disp not in allowed:
            raise RoomError(400, f"disposition for {tag} must be one of {allowed}, got {disp!r}"
                                 + ("; answered takes one of the item's options" if disp == "answered" else ""))
        answered.append((tag, disp, text))
    files = ask_files(ask)
    # The bridge off: the answer events are the whole record; no relay copy (cxc `_34` §4).
    relay = _answer_file(files[0], items, answered) if files and config.BRIDGE_ENABLED else None
    # A withdrawal is also sent to oc, as the room tool's is (the owner, room:5009).
    told = lambda disp: [ask["from"]] + ([config.WITHDRAW_TOLD] if disp == "withdrawn" and ask["from"] != config.WITHDRAW_TOLD else [])
    # The body names the item (tag and title) beside the owner's reply, so a later reader is never handed a bare "A1" (P37-16).
    quoted = lambda tag, disp, text: f"{tag}: {items[tag]['text']}\n" + "\n".join(f"> {ln}" for ln in (text.strip() or disp).splitlines())
    made = [db.record(log, store, frm="jake", to=told(disp), kind="answer", arc=ask.get("arc"),
                      body=quoted(tag, disp, text), refs=[ask_id],
                      meta=dict({"tag": tag, "disposition": disp, "reply": text.strip() or disp}, **({"relay_file": relay} if relay else {})))
            for tag, disp, text in answered]
    return {"ask": ask_id, "answered": [e["id"] for e in made], "to": ask["from"], "relay_file": relay,
            "filename": relay.split("/", 1)[1] if relay else None}
