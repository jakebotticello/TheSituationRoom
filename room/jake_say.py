"""SOP #1 at the owner-directed send (P57-5; the owner via Archi room:1694549, design YES revw room:1699125).

A chair's turn-end reply already shows in the owner's Conversation pane (conversation.selects), so a routine wrap-up `say` to him is
the double post SOP #1 forbids. The one check, called by the chair `say` (mcp.Room._say) and the guest `say`
(guest_room.GuestRoom._say), decides by structure and never reads the body:

  · an original to=huddle is exempt (the room expands it to recipients that include the owner; the group is his own choice);
  · `alert=true` is the sender's declaration of an urgent alert, legal only on a say to the owner, and visible as meta.alert;
  · a `refs` entry that is a well-formed room:N id of an event FROM the owner, TO this sender, on the sender's own arc is a reply
    to his cited message (the ref proves the thread, not that he asked for a reply);
  · any other say with the owner among its addresses is refused with the reason named, and nothing is logged or relayed.

A decision is the `ask` tool, a different path that this check never sees."""
from .store import ROOM_ID

REFUSAL = ("say: not sent to the owner: a routine wrap-up is your turn-end reply, which already shows in his Conversation pane "
           "(SOP #1); put it in your reply. A decision goes through ask; an urgent alert is say with alert=true; a reply "
           "to a message of his cites that message in refs. To reach others as well, send them their own say without the owner.")


def replies_to_jake(store, sender, arc, refs):
    """Whether a ref cites a message from the owner to `sender` on `arc`. A ref that is not a well-formed room:N id, names no event,
    or names anything else is skipped, never an error."""
    for ref in refs:
        if not isinstance(ref, str) or not ROOM_ID.fullmatch(ref):
            continue
        ev = store.get(ref)
        to = (ev or {}).get("to") or []
        if ev and ev.get("from") == "jake" and ev.get("arc") == arc and sender in (to if isinstance(to, list) else [to]):
            return True
    return False


def check(store, sender, arc, to, refs, alert, huddle=False):
    """None when the say may go, else the text the caller raises as its own ToolError. `to` is the resolved address list;
    `huddle` is true for an original to=huddle."""
    if alert is not None and not isinstance(alert, bool):
        return "say: alert must be true or false"
    owner_directed = "jake" in to and not huddle
    if alert and not owner_directed:
        return "say: alert is for a say to jake"
    if not owner_directed or alert or replies_to_jake(store, sender, arc, refs):
        return None
    return REFUSAL
