"""The OC conversation snapshot (oc#49; owner room:13504/13622; oc g22 room:13611/13639/13727, cxc2 room:13578/13657): the
last messages of the owner's Conversation pane, which an OC-role occupant reads at boot as one more READ entry of its canon
manifest.

    conversation.selects(ev, chair, arc)       the pane's selector, the Python twin of web/panels/chair.js:316-317
    conversation.render(selected, chair)       per message: `<id> · <ts> · <the owner | the chair>`, then its text verbatim
    conversation.chairs_of(ev)                 the chairs whose pane selects ev: its conv_index (arc, chair) rows
    conversation.page(log, arc, chair, limit, before=None) -> (events oldest..newest, older_before, more)
    conversation.last_from(log, chair, arc, n=None)            the boot snapshot, off the same index as page (oc#41)

🔴 The selector must stay equal to the pane's: `web/tests/fixtures/conversation_selector.json` holds events and the ids
the pane selects, and BOTH this module's test and a web node test read it (occ S1). Change one, run both.

oc#41 (oc room:17943, cxc2 17962, occ 19588): the pane and the snapshot read ONE index, the log's conv_index (arc, chair,
event_rowid), filed by chairs_of through `selects` in the event's own transaction (room/db.py), so a busy room never pushes
the owner's older messages out of reach and the snapshot never names a message the pane can't page to. L2a (oc 191008, REV
190986): the page order is the durable rowid, not the Store's first-sight order, and a page is one indexed read.
"""
import re

from . import config


class NotInConversation(ValueError):
    """A `before` cursor that is not one of this chair's Conversation events: the route answers 400 with it."""


def selects(ev, chair, arc):
    """The Conversation pane's direct-conversation predicate: this arc, a room event (not a relay file), and the owner to
    this chair or this chair to the owner. Parameterised by the booting chair, never the literal "oc". Not a huddle message
    (meta.huddle, room/huddle.py): that is a group's, shown in the Huddle feed (owner room:148575)."""
    to = ev.get("to") or []
    to = to if isinstance(to, list) else [to]
    if not chair or not arc or ev.get("arc") != arc or not str(ev.get("id") or "").startswith("room:"):
        return False
    if isinstance(ev.get("meta"), dict) and ev["meta"].get("huddle") is True:
        return False
    return (ev.get("from") == "jake" and chair in to) or (ev.get("from") == chair and "jake" in to)


def chairs_of(ev):
    """The chairs whose Conversation pane selects `ev`, in address order: the owner's message files under each chair it is
    to, a chair's message to the owner under that chair. Decided by `selects`, the one predicate, never a copy of it."""
    to = ev.get("to") or []
    to = to if isinstance(to, list) else [to]
    candidates = to if ev.get("from") == "jake" else [ev.get("from")]
    return [c for c in dict.fromkeys(candidates) if isinstance(c, str) and selects(ev, c, ev.get("arc"))]


def page(log, arc, chair, limit, before=None):
    """One page of `chair`'s Conversation in `arc`: the newest `limit` events older than `before` (None: the newest),
    oldest first, in rowid order. -> (events, older_before, more): `older_before` is the id to pass as `before` for the next
    older page, None when there is none. NotInConversation for a `before` that is not one of this chair's events in `arc`."""
    cut = None
    if before is not None:
        m = re.fullmatch(r"room:(\d+)", str(before))
        if not m or not log.conversation_has(arc, chair, int(m.group(1))):
            raise NotInConversation(f"before {before!r} is not one of {chair}'s Conversation events in {arc}")
        cut = int(m.group(1))
    got, more = log.conversation_page(arc, chair, limit, cut)
    return got, (got[0]["id"] if more and got else None), more


def last_from(log, chair, arc, n=None):
    """The boot snapshot: the newest n of the same index `page` reads, oldest first. n defaults to
    config.OC_CONVERSATION_MESSAGES (owner room:14095)."""
    n = config.OC_CONVERSATION_MESSAGES if n is None else n
    return page(log, arc, chair, n)[0]


def render(selected, chair):
    """What the pane shows, and nothing else (owner room:13622): a header line, then the displayed text verbatim."""
    out = [f"OC CONVERSATION SNAPSHOT · {chair} · the last {len(selected)} message(s) of the owner's Conversation pane, "
           "oldest first", ""]
    if not selected:
        out.append("(no messages yet)")
    for e in selected:
        who = "Owner" if e.get("from") == "jake" else chair
        text = e.get("body") if e.get("body") not in (None, "") else (e.get("subject") or "")
        out += [f"{e.get('id')} · {e.get('ts')} · {who}", str(text), ""]
    return "\n".join(out).rstrip("\n") + "\n"
