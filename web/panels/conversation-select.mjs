// The direct-conversation predicate: this arc, a room event (not a relay file), not a huddle message (meta.huddle), and
// the owner to `chair` or `chair` to the owner.
// The one browser copy, imported by chair.js and by fixtures.js's /api/conversation. The Python twin is room/conversation.py
// selects(); both are pinned by web/tests/fixtures/conversation_selector.json. Change one, run both.
export function selects(ev, arc, chair) {
  const to = [].concat(ev?.to || []);
  if (!arc || !chair || ev?.arc !== arc || !String(ev?.id || "").startsWith("room:")) return false;
  if (ev.meta?.huddle === true) return false;
  return (ev.from === "jake" && to.includes(chair)) || (ev.from === chair && to.includes("jake"));
}
