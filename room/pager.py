"""pager.py v2: the room picks incidents and one reachable OC sends each page once through say to=phone.

    p = Pager(store, log, arc, reachable=..., ready=...)
    p.pass_()                 the daemon tick's poll: records pages, results, skips and failures; -> how many it recorded

AN INCIDENT is an open A-item on the owner's Desk: any `kind: ask` to jake with a `- A<n>:` item, such as a chair's own Desk
ask. The room's own incident reports (occupancy.not_going, requests._fail_final, approve.desk_lease's OC cap) are says
to OC and the Desk since oc 214014, never an ask, so they are not incidents. A push approval ask (meta.push_approval) is not one either: the broker
prompts the phone itself. An ask the pager raised itself carries meta MARK and is never an incident, so a
page failure never pages about itself (oc g63 room:46195 #1). An ask older than MAX_AGE_S when first seen is never paged:
turning the pager on does not page the Desk's backlog.
ONE INCIDENT ID per underlying problem (incident_of), so a handoff's ack alarm and its final failure page once, not twice.
SENDING: the first page of an incident goes at once. Later asks on it inside COALESCE_S of its last page are held and go
as ONE follow-up when the window ends, except an escalation to a final failure (handoff_failed), which goes at once, one
time. At most CAP pages in any CAP_S; an ask past the cap is skipped.
A PAGE is a say to one room-reachable OC carrying the whole text or an explicit cut with a full-ask reference. The OC
sends it and replies with refs=[the page's id] and the tool's JSON result verbatim. Only delivered=true records sent;
unconfirmed, malformed or missing receipts report delivery UNKNOWN without retrying. Old pages keep their result
interpretation on replay. No reachable OC is a failure. A cap skip or a failure is ONE notice naming the incident, a system row
marked error that Since You Last Checked lists (P37-34); it is never an ask on the owner's Desk, and sweep_old withdraws the old ones.
DURABLE: every decision is an event in the log, and the pass derives its state from the log alone, so a restart re-pages
nothing.
"""
import json
import time

from . import clock, db, desk, roomconfig
from .store import MAIL, keys_of

COALESCE_S = 10 * 60
CAP, CAP_S = 6, 60 * 60
RESULT_S = 10 * 60
MAX_AGE_S = 15 * 60
MARK = "pager"                      # meta key on every event the pager records
EVENTS = ("page", "page_sent", "page_skipped", "page_failed")    # its rows' meta.event: a page, then one result
NOTICES = ("page_skipped", "page_failed")    # the results that were once an A1 on the Desk, now a failures notice (P37-34)
FINAL = "handoff_failed"          # the escalation from retrying to final failure (cxc2 room:45887)
TEXT_MAX = 2000                    # UTF-8 bytes: the say to=phone body cap
WALK_LIMIT = 500                    # events per page of the reply walk (_replies)


def a_items(ev):
    """The `- A<n>:` item texts of an ask, in order."""
    return [it["text"] for it in desk.parse_ask(ev.get("body") or "")[0] if it["tag"].startswith("A")]


def is_incident(ev):
    """A push approval is never one: the broker's own phone prompt, with its Approve and Deny buttons, is the page (P57-6). A text copy
    here would carry no request id and no buttons, and would stay on the phone after the request was decided or expired."""
    meta = ev.get("meta") or {}
    return (ev.get("kind") == "ask" and "jake" in (ev.get("to") or []) and not meta.get(MARK) and not meta.get("push_approval")
            and bool(a_items(ev)))


def incident_of(ev):
    """The one id of the problem an ask is about: its handoff request (the ack alarm and the final failure share it),
    else its chair and generation (not_going), else the ask itself."""
    m = ev.get("meta") or {}
    if m.get("request"):
        return f"handoff:{m['request']}"
    if m.get("chair") and m.get("generation") is not None:
        return f"{m['chair']}.g{m['generation']}"
    return ev["id"]


def open_items(log, ev):
    """P37-4 #3: the A-item texts of `ev` the Desk still counts open. Each tag is judged by the Desk's own reader
    (desk.answered over the log's answers to this ask), so the owner's answer, a withdrawal or an addressed chair's closes only
    its own item and a whole-ask answer closes all."""
    return desk.open_a_items(ev, log.answers_of(ev["id"]))


def _text(asks, follow_up, log):
    head = open_items(log, asks[-1])[0]
    text = (f"TSaR update ({len(asks)}): " if follow_up else "TSaR: ") + head
    raw = text.encode("utf-8")
    if len(raw) <= TEXT_MAX:
        return text
    tail = f"… [cut; full ask at {asks[-1]['id']}]"
    return raw[:TEXT_MAX - len(tail.encode('utf-8'))].decode("utf-8", errors="ignore") + tail


class Pager:
    def __init__(self, store, log, arc, reachable=None, ready=None, now=time.time, mode=None):
        """`reachable(chair)`: a live ROOM occupant (Approvals.room_reachable): a page is db.record mail, which rings a
        room chair only. `ready()`: the room knows who is reachable; until then no pass judges anything."""
        self.store, self.log, self.arc = store, log, arc
        self.reachable = reachable or (lambda chair: False)
        self.ready = ready or (lambda: True)
        self.now = now
        self.mode = mode or (lambda: "live")      # the room's mode (mode.py)
        self._swept = False

    def _record(self, to, kind, body, **meta):
        return db.record(self.log, self.store, frm="room", to=to, kind=kind, arc=self.arc, body=body,
                         meta=dict(meta, **{MARK: True}))

    def _notice(self, event, incident, why, sources, page=None, outcome="not sent"):
        """A cap skip or a failure (P37-34): a marked system row with meta.error, which Since You Last Checked already lists
        under its failures (away.FAILURES). It is no ask, so it never reaches the owner's Desk, and never an incident itself."""
        return self._record(["room"], "system", f"phone page for {incident} {outcome} ({why})", event=event,
                            incident=incident, sources=sources, page=page, why=why, error=True)

    def sweep_old(self):
        """P37-34: once per process, withdraw the pager's own still-open asks from before the move to _notice. Exactly the
        rows this class raised: from the room, to jake, MARK, a notice event. Each close is the Desk's own withdrawal
        (desk.closes honours disposition withdrawn), told to nobody. -> how many it closed."""
        if self._swept:
            return 0
        n = 0
        for ev in list(self.store.bucket(*(("event", k) for k in NOTICES))):
            if (ev.get("from") != "room" or ev.get("kind") != "ask" or "jake" not in (ev.get("to") or [])
                    or not (ev.get("meta") or {}).get(MARK) or not open_items(self.log, ev)):
                continue
            db.record(self.log, self.store, frm="room", to=["room"], kind="answer", arc=ev.get("arc") or self.arc,
                      body="phone-page notices now go to Updates, not the Desk (P37-34)", refs=[ev["id"]],
                      meta={"disposition": "withdrawn", MARK: True})
            n += 1
        self._swept = True                                  # only after the whole loop: a raise leaves the rest to the next pass
        return n

    def _open_asks(self, asks, disposed):
        """This arc's incident asks among `asks` that nobody has disposed of and that still have an open A-item (P37-4 #3), in
        order."""
        out = []
        for ev in asks:
            if ev["id"] in disposed or ev.get("arc") != self.arc or not is_incident(ev):
                continue                              # another arc's ask is that arc's, not this room's
            if open_items(self.log, ev):
                out.append(ev)                        # else every A-item is answered or withdrawn: nothing to page
        return out

    def pass_(self):
        if not self.ready():
            return 0
        self.sweep_old()                                    # even Dormant: it only closes asks, and costs no seat a turn
        if self.mode() == "dormant":                         # Dormant (P11-5): the room spends nothing on its own
            return 0
        now = self.now()
        # THE INDEX (store.py), in first-sight order: the pager's own rows. The asks come from the Desk's open set
        # (desk.open_set), which holds the room's asks whether or not the Store still does. A raw relay file is not one: a
        # relay seat's ask arrives as its import, and the room's own mirror of an ask is never imported (cc1 room:48614). Replies
        # are mail, which may be evicted: `_replies` walks the log for them.
        mine = [e for e in self.store.bucket(*(("event", k) for k in EVENTS))
                if e.get("from") == "room" and e["meta"].get(MARK)]
        pages = [e for e in mine if e["meta"]["event"] == "page"]
        done = {e["meta"].get("page") for e in mine if e["meta"]["event"] != "page"}
        disposed = {s for e in mine for s in e["meta"].get("sources") or ()}
        n = self._results(pages, done, now)

        # ---- the asks nobody has disposed of, by incident, oldest first ---------------------------------------------
        candidates, _ = desk.open_set(self.store)
        open_asks = self._open_asks(candidates, disposed)
        held = {}
        for ev in open_asks:
            at = clock.epoch(ev.get("ts"))
            if at is None or now - at > MAX_AGE_S:
                continue                              # the backlog, or a stamp we cannot read: never paged
            held.setdefault(incident_of(ev), []).append(ev)
        for incident, asks in held.items():
            last = [p for p in pages if p["meta"].get("incident") == incident]
            last_at = clock.epoch(last[-1].get("ts")) if last else None
            final = (any((a.get("meta") or {}).get("event") == FINAL for a in asks)
                     and not any(p["meta"].get("final") for p in last))
            if last_at is not None and now - last_at < COALESCE_S and not final:
                continue                              # coalescing: the follow-up goes when the window ends
            self._send(incident, asks, bool(last), final, pages, now)
            n += 1
        return n

    def _send(self, incident, asks, follow_up, final, pages, now):
        sources = [a["id"] for a in asks]
        recent = [p for p in pages if (clock.epoch(p.get("ts")) or 0) > now - CAP_S]
        if len(recent) >= CAP:
            return self._notice("page_skipped", incident, f"over the cap of {CAP} pages an hour", sources)
        cfg = roomconfig.current()
        sender = next((h for h in cfg.holders("OC", self.arc) if self.reachable(h)), None)
        if sender is None:
            return self._notice("page_failed", incident, f"no reachable OC chair on {self.arc} to send it", sources)
        text = _text(asks, follow_up, self.log)
        page = self._record(
            [sender], "say", f"PAGE {incident}: send this once with room.say to=phone, the body exactly:\n"
                           f"{text}\nThen say to room with refs = [this message's id] and the tool's JSON result verbatim, "
                           "without a code fence. Do not retry an unconfirmed send.",
            event="page", incident=incident, sources=sources, text=text, final=final, transport="phone")
        pages.append(page)
        return page

    def _replies(self, waiting):
        """page id -> its first reply (a say or report from one of the page's recipients naming it), first in first-sight
        order. It walks the log from the oldest waiting page to the head captured before the walk, reading evicted rows
        back, so a restart that finds an old unresolved page still sees the real reply, however old."""
        found = {}
        if not waiting:
            return found
        head, cursor = self.store.seq, min(p["seq"] for p in waiting.values())
        while cursor < head:
            batch = self.store.events_since(cursor, limit=WALK_LIMIT)
            if not batch:
                break
            for e in batch:
                if e["seq"] > head or MAIL not in keys_of(e) or e.get("kind") not in ("say", "report"):
                    continue
                for ref in e.get("refs") or ():
                    p, have = waiting.get(ref), found.get(ref)
                    if (p is not None and e.get("from") in p["to"]
                            and ((p.get("meta") or {}).get("transport") != "phone" or e.get("to") == ["room"])
                            and (have is None or self.store.first_sight(e["id"]) < self.store.first_sight(have["id"]))):
                        found[ref] = e
            cursor = batch[-1]["seq"]
        return found

    def _phone_result(self, page, reply):
        """A phone receipt reports delivery, refusal or uncertainty; none of these results retries the page."""
        from .mcp import CAPPED_SAY

        try:
            receipt = json.loads((reply.get("body") or "").removeprefix(CAPPED_SAY))
        except (ValueError, RecursionError):
            receipt = None
        delivered = receipt.get("delivered") if isinstance(receipt, dict) else None
        unconfirmed = receipt.get("unconfirmed", False) if isinstance(receipt, dict) else True
        m = page["meta"]
        if delivered is True and unconfirmed is False:
            return self._record(["room"], "system", f"page {page['id']} for {m['incident']} sent: {reply['body'][:200]}",
                                event="page_sent", incident=m["incident"], page=page["id"], reply=reply["id"])
        refused = delivered is False and unconfirmed is False
        return self._notice("page_failed", m["incident"],
                            "phone send refused" if refused else "may have been sent; receipt unconfirmed or malformed; no retry",
                            [], page=page["id"], outcome="not delivered" if refused else "delivery UNKNOWN")

    def _results(self, pages, done, now):
        """Each page with no result yet: its sender's reply decides it, or RESULT_S of silence fails it."""
        waiting = {p["id"]: p for p in pages if p["id"] not in done}
        replies = self._replies(waiting)
        n = 0
        for p in waiting.values():
            m, reply = p["meta"], replies.get(p["id"])
            if reply is not None and m.get("transport") == "phone":
                self._phone_result(p, reply)
            elif reply is not None and "not sent" in (reply.get("body") or "").lower():
                self._record(["room"], "system", f"page {p['id']} for {m['incident']} skipped: {(reply.get('body') or '')[:200]}",
                             event="page_skipped", incident=m["incident"], page=p["id"], reply=reply["id"])
            elif reply is not None:
                self._record(["room"], "system", f"page {p['id']} for {m['incident']} sent: {(reply.get('body') or '')[:200]}",
                             event="page_sent", incident=m["incident"], page=p["id"], reply=reply["id"])
            elif now - (clock.epoch(p.get("ts")) or now) > RESULT_S:
                self._notice("page_failed", m["incident"], f"no result from {', '.join(p['to'])} in {RESULT_S // 60} min",
                             [], page=p["id"], outcome="delivery UNKNOWN; may have been sent; no retry"
                             if m.get("transport") == "phone" else "not sent")
            else:
                continue
            n += 1
        return n
