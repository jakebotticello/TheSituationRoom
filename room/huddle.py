"""The huddle (oc room:147002; owner room:146988): one group conversation per arc, the owner plus the chairs they tick.

    members(arc)              the chairs ticked for `arc`, the owner implied: [] when none
    set_members(arc, chairs)  replace them -> the stored list. A name that is no seat, or a seat of another arc, and was never
                              ticked here is refused by name (oc#206, cc11#6); a stored member whose seat is gone or has
                              left the arc is dropped quietly (oc#200)
    drop(chair)               a removed seat leaves every arc's huddle
    route(arc, sender)        -> (to, prefix) for a say to "huddle": everyone but the sender, and the line each reads first
    page(log, arc)            the newest PAGE_MAX huddle events of `arc`, oldest first

state/huddle.json holds {arc: {"members": [chair, ...]}}. A message to the huddle is stored once, `to` already expanded and
meta.huddle true, so it is delivered, read and woken for like any mail; the prefix is part of its body. Membership is read when
the message is sent, never when it is read.

A cross-room huddle (huddle_cross, orch#140 S3) travels as letters, and a letter carries no meta, so its first body line is a
marker: `[huddle h-<12 hex> | <who is in> | reply to <chair>@<tag>]`. new_id, marker and parse_marker are its whole grammar.
"""
import re
import secrets

from . import config, jsonstore, roomconfig

PATH = config.STATE / "huddle.json"
ADDRESS = "huddle"
PAGE_MAX = 200
MARKER = re.compile(r"\[huddle (h-[0-9a-f]{12}) \| [^\n\]]{1,300}\]\n")      # the first line of a body, newline included


class HuddleError(ValueError):
    """A huddle request the room refuses; the message names what was wrong."""


def _in_arc(chair, arc, seats):
    """Whether `chair` is a seat of `arc` (a seat with no arc is the room's own)."""
    return chair in seats and (seats[chair].arc or config.ROOM_ARC) == arc


def members(arc, path=None):
    row = jsonstore.load(path or PATH).get(arc)
    seats = roomconfig.current().chairs     # a stored id that is no seat of this arc now is dropped, never routed to
    return [c for c in row.get("members", []) if _in_arc(c, arc, seats)] if isinstance(row, dict) else []


def set_members(arc, chairs, path=None):
    if not isinstance(arc, str) or not arc:
        raise HuddleError("huddle: arc must be a non-empty string")
    if not isinstance(chairs, list) or not all(isinstance(c, str) for c in chairs):
        raise HuddleError("huddle: members must be a list of chair names")
    path = path or PATH
    seats = roomconfig.current().chairs
    kept = []

    def save(table):
        # Read and validated under jsonstore.update's per-path lock, so two saves cannot both judge a stale `stored`; a raise
        # leaves the file as it was.
        row = table.get(arc)
        stored = row.get("members", []) if isinstance(row, dict) else []
        # oc#206: a name that is no seat and was never ticked here (a relay participant, a guest) is refused by name, so a tick
        # never reads as saved and reaches nobody. A stored member whose seat is gone is still dropped quietly (oc#200: a save
        # must not fail on a dead member), and `jake` is implied, so a stray one is ignored.
        unknown = [c for c in dict.fromkeys(chairs) if c not in seats and c not in stored and c != "jake"]
        if unknown:
            raise HuddleError(f"huddle: {', '.join(unknown)} {'is' if len(unknown) == 1 else 'are'} not a seat in this room, "
                              "so the huddle cannot reach it; only seats can be ticked")
        # cc11#6: a seat of another arc would be sent this arc's huddle; refused by name, or dropped when already stored.
        other = [c for c in dict.fromkeys(chairs) if c in seats and not _in_arc(c, arc, seats) and c not in stored]
        if other:
            raise HuddleError(f"huddle: {', '.join(other)} {'is' if len(other) == 1 else 'are'} not a seat of {arc}, so it "
                              "cannot join this arc's huddle")
        kept[:] = [c for c in dict.fromkeys(chairs) if _in_arc(c, arc, seats)]    # a dead or other-arc stored name is dropped
        table[arc] = {"members": list(kept)}

    jsonstore.update(path, save)
    return kept


def drop(chair, path=None):
    """A seat that is gone leaves every arc's huddle. -> the arcs it was dropped from. Writes only when it was a member."""
    gone = []

    def leave(table):
        for arc, row in table.items():
            if isinstance(row, dict) and chair in row.get("members", []):
                row["members"] = [c for c in row["members"] if c != chair]
                gone.append(arc)
        return None if gone else False

    jsonstore.update(path or PATH, leave)
    return gone


def route(arc, sender, path=None):
    """The recipients of `sender`'s say to "huddle" and the line it opens with. `sender` is a chair or "jake". Refused by name:
    no members yet, or a sender that is neither the owner nor a member."""
    ticked = members(arc, path)
    if not ticked:
        raise HuddleError(f"huddle: nobody is in the {arc} huddle; the owner ticks chairs first")
    group = ["jake", *ticked]
    if sender not in group:
        raise HuddleError(f"huddle: {sender} is not in the {arc} huddle ({', '.join(group)})")
    return [g for g in group if g != sender], f'[huddle with {", ".join(group)}: reply with to="{ADDRESS}"]\n'


def new_id():
    return "h-" + secrets.token_hex(6)


def marker(huddle_id, names, reply_to):
    """-> the marker line for a cross-room huddle, newline included. Refused by name when it would not parse back."""
    line = f"[huddle {huddle_id} | {', '.join(names)} | reply to {reply_to}]\n"
    if not MARKER.fullmatch(line):
        raise HuddleError("huddle: the marker line would be malformed or over 300 characters of participants; fewer rooms or shorter names")
    return line


def parse_marker(body):
    """-> (huddle_id, marker line) when `body` opens with a marker, else None. Only the first line counts."""
    found = MARKER.match(body) if isinstance(body, str) else None
    return (found.group(1), found.group(0)) if found else None


def page(log, arc):
    return log.huddle_page(arc, PAGE_MAX)
