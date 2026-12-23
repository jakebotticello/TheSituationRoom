"""The Decision Desk, built from the ROOM LOG (Phase 4 row 3). The relay files are imported into it.

An ask is a `kind: ask` event to `jake`: a chair's `room.ask`, or a relay seat's `from_<seat>_to_jake_<n>.md`
(`relay-kind: ask`) imported by `import_relay`. Items are column-0 `- D<n>: text` and `- A<n>: text` lines; lines
indented two or more spaces under one join it, and an indented `options: a | b` becomes choices. An item is open
until a `kind: answer` event refs the ask with that item's `meta.tag` (or with no tag, which answers every item):
the owner's cockpit answer, or the asker's own `relay-closes:` (`<arc>/<file>#<tag> resolved|withdrawn|superseded`),
imported. A relay answer file never counts as the owner's: a file's author is only its filename.

The relay files stay (Phase 4 row 6): the log is the source, not the only copy. Grammar mirrors canon_console.py
parse_ask; nothing is imported from that tree.
"""
import re
import threading
from datetime import datetime, timezone

from . import config, db

ITEM_RE = re.compile(r"^- ([DA][1-9][0-9]*): (.+)$")
ASK_FILE_RE = re.compile(r"^from_([A-Za-z0-9][A-Za-z0-9_-]*)_to_jake_([0-9]+)\.md$", re.I)
CLOSE_DISPOSITIONS = {"resolved", "withdrawn", "superseded"}
DECISION, APPROVAL = "decision", "approval"      # an ask's `meta.ask_type`, stamped where it is made (oc#55)


def ask_type(ev):
    """DECISION or APPROVAL (oc#55, cxc2 room:21881). The stamp an ask got where it was made; anything but DECISION
    is an approval. An unstamped (older) ask fails CLOSED: an approval when it looks like one, by the ladder's subject
    (oc#53) or an item starting "allow " (the ladder's text before oc#53)."""
    stamp = (ev.get("meta") or {}).get("ask_type")
    if stamp is not None:
        return DECISION if stamp == DECISION else APPROVAL
    if (ev.get("subject") or "").startswith("approval ask:"):
        return APPROVAL
    return APPROVAL if any(it["text"].startswith("allow ") for it in parse_ask(ev.get("body") or "")[0]) else DECISION


def irrevocable(answer):
    """Whether `answer` closes the items it names under ANY role table: the owner's, an import, a withdrawal, an administrative
    close. The one clause of `closes` that does not read the live config, so a closure by it can never reopen."""
    m = answer.get("meta") or {}
    return bool(answer.get("from") == "jake" or m.get("source_file") or m.get("disposition") == "withdrawn" or m.get("administrative"))


def closes(answer, ask):
    """Whether `answer` closes Desk items of `ask`: the owner's, an import (import_relay authorized it: the owner's file or the
    asker's relay-closes), a withdrawal (anyone's, with a reason), an OC/DESK administrative close (oc#55), or a chair
    the ask was addressed to, by name or by a role it holds. Any other chair's answer hides nothing (cxc2 room:21881)."""
    if irrevocable(answer):
        return True
    from .bridge import _addressed_to       # the one addressing predicate (occ F1); bridge imports desk, so at call time
    return _addressed_to(ask, answer.get("from"))


def answered(answers, ask, tag=None):
    """The first of `answers` (answer events that ref `ask`, in log order) that counts against `ask`, or against its
    item `tag`: a whole-ask answer counts against every item, and with no tag any answer counts. On an ask to the owner
    only an answer `closes` honors counts; on any other ask, every answer does. The ONE reader of "is this answered"
    (oc#87): the Desk, the answer tool and the owner's cockpit all ask it, so none can count an answer another ignores."""
    jake = "jake" in (ask.get("to") or [])
    return next((a for a in answers if (tag is None or (a.get("meta") or {}).get("tag") in (None, tag))
                 and (not jake or closes(a, ask))), None)


def parse_ask(text):
    """(items, candidate_lines). See module doc for the grammar."""
    items, candidates, seen, current, in_section = [], [], set(), None, False
    for line in text.replace("\r\n", "\n").split("\n"):
        if current is not None and line[:2] == "  " and line.strip():
            cont = line.strip()
            if cont.lower().startswith("options:"):
                current["options"] = [o.strip() for o in cont[len("options:"):].split("|") if o.strip()]
            else:
                current["text"] = f"{current['text']} {cont}"
            continue
        current = None
        if line.startswith("#"):
            in_section = line.strip().lower() in ("## decisions", "## actions")
            continue
        m = ITEM_RE.match(line)
        if m and m.group(1) not in seen:
            seen.add(m.group(1))
            current = {"tag": m.group(1), "pane": "decision" if m.group(1)[0] == "D" else "action",
                       "text": m.group(2).strip(), "options": []}
            items.append(current)
        elif m or (in_section and line.startswith("- ")):
            candidates.append(line)
    return items, candidates


def _split_list(value):
    return [p.strip() for p in (value or "").split(",") if p.strip()]


def _age_s(ts):
    try:
        t = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return int((datetime.now(timezone.utc) - t).total_seconds())


def _is_room(ev):
    return (ev.get("source") or {}).get("type") == "room"


def ask_files(ev):
    """The relay file(s) an ask event stands for, as `<arc>/<file>`: the one it was imported from, and the mirror
    a chair's `room.ask` wrote. How an answer file's `relay-answers:` finds its ask in the log."""
    m = ev.get("meta") or {}
    out = [m["source_file"]] if m.get("source_file") else []
    return out + [f"{ev.get('arc')}/{f}" for f in m.get("relay_files") or []]


def _desk_event(ev):
    """An ask or answer in the log: only these can already stand for a relay Desk file. (The bridge's own copy of
    relay mail for a chair is a `say` with a `source_file` too, and must not count as the file being imported.)"""
    return _is_room(ev) and ev.get("kind") in ("ask", "answer")


def delivered_elsewhere(ev):
    """An answer the bridge already hands a room chair as relay mail (it was imported from a relay file), or the owner's
    words the chair got through its own pane (prompts.EVENT, oc g66 49516 #4), so the chair's inbox must not serve it a
    second time, nor wake the chair for it. The owner still sees it: the ledger and the Conversation pane don't ask this."""
    meta = ev.get("meta") or {}
    return (ev.get("kind") == "answer" and bool(meta.get("source_file"))) or meta.get("event") == "vendor_prompt"


def answer_relay_files(events):
    """The relay copies of cockpit answers (`meta.relay_file`): the chair has the answer events, so the bridge must
    not hand it the file as well."""
    return {(e.get("meta") or {}).get("relay_file") for e in events if e.get("kind") == "answer"} - {None}


def import_relay(store, log, arc):
    """Bring the arc's relay Desk files into the log, once each. Idempotent: a file already standing behind an event
    (its `meta.source_file`, a chair's mirror in `meta.relay_files`, or the relay copy of a cockpit answer in
    `meta.relay_file`) imports nothing. The bridge off: nothing is imported. -> (events made, diagnostics)."""
    if not config.BRIDGE_ENABLED:
        return [], []
    with store.lock:
        evs = list(store.events.values())
    asks = {f: e for e in evs if _is_room(e) and e.get("kind") == "ask" for f in ask_files(e)}
    carried = {(e.get("meta") or {}).get(k) for e in evs if _desk_event(e) for k in ("source_file", "relay_file")}
    carried |= {f"{e.get('arc')}/{f}" for e in evs if _is_room(e) for f in (e.get("meta") or {}).get("relay_files") or []}
    made, diagnostics = [], []
    files = sorted((e for e in evs if (e.get("source") or {}).get("type") == "relay_file" and e.get("arc") == arc),
                   key=lambda e: (e.get("ts") or "", e["id"]))
    for ev in files:                                   # asks first, so an answer in the same pass finds its ask
        name, hdr = ev["id"].split("/", 1)[1], ev.get("header") or {}
        rel, am = f"{arc}/{name}", ASK_FILE_RE.match(name)
        if not am or (hdr.get("relay-kind") or "").lower() != "ask" or rel in carried:
            continue
        made.append(db.record(log, store, frm=am.group(1).lower(), to=["jake"], kind="ask", arc=arc,
                              body=ev.get("body") or "", meta={"source_file": rel, "ask_type": DECISION}))
        asks[rel] = made[-1]
        carried.add(rel)
    for ev in files:
        name, hdr = ev["id"].split("/", 1)[1], ev.get("header") or {}
        rel = f"{arc}/{name}"
        if rel in carried:
            continue
        closing = _closures(ev, name, hdr, arc, diagnostics)
        for item_id, answer in closing:
            target_file, _, tag = item_id.partition("#")
            ask = asks.get(target_file)
            if ask is None:
                diagnostics.append(f"{rel}: names {item_id}, which is not an ask in the log")
                continue
            # Already closed, by the Desk's own reading (oc#87 F1): a stranger's answer must not swallow the owner's file. The answers are
            # the log's, so an answer the Store no longer holds counts, and one this pass just made is already there.
            if answered(log.answers_of(ask["id"]), ask, tag):
                continue
            made.append(db.record(log, store, frm=answer["by"], to=[ask["from"]], kind="answer", arc=arc,
                                  body=answer["text"] or answer["disposition"], refs=[ask["id"]],
                                  meta={"tag": tag, "disposition": answer["disposition"], "source_file": rel}))
    return made, diagnostics


def import_dirty_relay(store, log, dirty_arcs):
    """Import changed arcs; keep failed or diagnostic arcs for the next pass."""
    diagnostics = []
    for arc in sorted(dirty_arcs):
        _, arc_diags = import_relay(store, log, arc)
        diagnostics.extend(arc_diags)
        if not arc_diags:
            dirty_arcs.discard(arc)
    return diagnostics


def _closures(ev, name, hdr, arc, diagnostics):
    """[(item_id, {by, disposition, text})] a relay file closes: only the asker's relay-closes. A file's author is its
    filename, which anyone who can write the relay folder can set, so a `from_jake` file is never the owner's answer
    (the owner answers in the cockpit)."""
    kind = (hdr.get("relay-kind") or "").lower()
    if ev.get("from", "").lower() == "jake":
        return []          # ignored on purpose, not a failure: no diagnostic (P46-36), the bridge names the refusal to a chair
    am = ASK_FILE_RE.match(name)
    if hdr.get("relay-closes") and kind not in ("ask", "closes"):
        diagnostics.append(f"{arc}/{name}: relay-closes ignored on relay-kind '{kind or '(none)'}'")
        return []
    if not am or kind not in ("ask", "closes"):
        return []
    out, author = [], am.group(1).lower()
    for entry in _split_list(hdr.get("relay-closes")):
        item_id, _, disposition = entry.rpartition(" ")
        item_id = item_id.strip() or disposition
        if disposition.lower() not in CLOSE_DISPOSITIONS:
            diagnostics.append(f"{arc}/{name}: closure without resolved|withdrawn|superseded: {entry}")
            continue
        t_arc, _, rest = item_id.partition("/")
        t_auth = ASK_FILE_RE.match(rest.split("#", 1)[0])
        if t_arc != arc or not t_auth or t_auth.group(1).lower() != author:
            diagnostics.append(f"{arc}/{name}: closure by {author} ignored (not the asker, or another arc): {item_id}")
            continue
        out.append((item_id, {"by": author, "disposition": disposition.lower(), "text": ""}))
    return out


def _asks_to_jake(events):
    """(asks to `jake`, {ask id: its answers in log order}) from the room's own events."""
    asks, answers = [], {}
    for ev in events:
        if not _is_room(ev):
            continue
        if ev.get("kind") == "ask" and "jake" in (ev.get("to") or []):
            asks.append(ev)
        elif ev.get("kind") == "answer":
            for ref in ev.get("refs") or []:
                answers.setdefault(ref, []).append(ev)
    return asks, answers


APPROVABLE_META = ("delete_request", "prune_rule", "runner_reset", "push_approval")


def approvable(ev):
    """Whether the owner's Desk may answer this ask `approve` (P45-4): only a delete request, a standing-rule filing or a broker-reset ask
    (the runner tool's ask_reset), which the room itself made. Ordinary done, deferred or withdrawn never authorize a delete; the sweeps honor an explicit approve from the owner alone."""
    return any((ev.get("meta") or {}).get(key) for key in APPROVABLE_META)


def on_desk(ev):
    """Whether the Decision Desk reads this ask (P34-3, owner room:1364285): never a push approval, which the push broker card and
    the phone answer. Its ask stays in the log, as the record the card binds its request to (push_approval.status, ask_for)."""
    return not (ev.get("meta") or {}).get("push_approval")


def _item_rows(ev):
    """An ask's Desk item rows before any answer: each parsed item, and the unparsed "X" row when the body has no item or has
    a candidate line that is not one. The one source of an ask's tags, for `_ask_row` and the Desk fold alike."""
    items, candidates = parse_ask(ev.get("body") or "")
    rows = [{"tag": it["tag"], "pane": it["pane"], "text": it["text"], "options": it["options"]} for it in items]
    if not items or candidates:
        rows.append({"tag": "X", "pane": "unparsed", "options": [],
                     "text": candidates[0] if candidates else (ev.get("subject") or "")})
    return rows


def _ask_row(ev, answers):
    """One ask as the Desk shows it: its items, each open or closed by `answered`, and how many are open."""
    rows = _item_rows(ev)
    for it in rows:
        a = answered(answers.get(ev["id"], []), ev, it["tag"])
        # meta.reply is the owner's bare reply (the body also carries the item title, P37-16); older and seat-authored rows have only the body
        ans = a and {"disposition": (a.get("meta") or {}).get("disposition") or "answered",
                     "text": (a.get("meta") or {}).get("reply") or a.get("body") or "",
                     "by": a.get("from"), "id": a["id"], "ts": a.get("ts")}
        it["state"], it["answer"] = ("closed" if ans else "open"), ans
    files = ask_files(ev)
    row = {"id": ev["id"], "ask": ev["id"], "arc": ev.get("arc"),
           "file": files[0].split("/", 1)[1] if files else ev["id"], "from": ev.get("from"),
           "source": "relay" if (ev.get("meta") or {}).get("source_file") else "room",
           "written_at": ev.get("ts"), "age_s": _age_s(ev.get("ts")), "items": rows,
           "approvable": approvable(ev), "open": sum(it["state"] == "open" for it in rows)}
    listed = (ev.get("meta") or {}).get("delete_list")      # a delete request's full list, behind the card's face (deletes.file)
    if row["approvable"] and isinstance(listed, list):
        row["detail"] = [{"name": n, "bytes": b} for n, b in listed]
    return row


def desk_rows(asks, answers):
    """The Desk's rows from asks to the owner and {ask id: its answers in log order}: the judgment `build_desk` runs over events,
    for a caller that already has the pair (the Desk fold, the log's own read)."""
    desk = [row for row in (_ask_row(ev, answers) for ev in asks if on_desk(ev)) if row["open"]]
    desk.sort(key=lambda r: (r["written_at"] or "", r["id"]))
    return desk


def build_desk(events):
    """DESK rows from the ROOM LOG: every ask to `jake` the Desk reads (on_desk) with at least one open item, oldest first.
    events: store.events.values(). Relay files count only once imported. -> (desk_rows, diagnostics)."""
    return desk_rows(*_asks_to_jake(events)), []


def open_tops(rows):
    """{"D": n, "A": n}: the highest OPEN tag number of each letter on the Desk, all arcs (0 when none): what `retag` numbers above."""
    top = {"D": 0, "A": 0}
    for row in rows:
        for it in row["items"]:
            if it["state"] == "open" and it["tag"][0] in top:
                top[it["tag"][0]] = max(top[it["tag"][0]], int(it["tag"][1:]))
    return top


def open_wait(rows, arc):
    """The open items of `arc`'s Desk asks as sorted "<ask id>:<tag>": the room's explicit owner-wait (silence._jake_wait)."""
    return sorted(f"{row['id']}:{it['tag']}" for row in rows if row.get("arc") == arc
                  for it in row["items"] if it["state"] == "open")


def open_a_items(ev, answers):
    """The `- A<n>:` item texts of `ev` the Desk still counts open, each tag judged by `answered` over `answers` (pager.open_items)."""
    return [it["text"] for it in parse_ask(ev.get("body") or "")[0]
            if it["tag"].startswith("A") and answered(answers, ev, it["tag"]) is None]


def fold_set(store):
    """The Desk fold's open set as (asks, {ask id: answers}), hidden asks included (desk_rows filters on_desk itself), as copies; None
    when no fold is registered or a desk_fold error is named (the error is set on a mismatch, a raise or a failed cross-check, and
    nothing clears it, so one error keeps every reader on the log until restart). Call under the store's lock, so the check and the
    read share one acquisition."""
    fold = store.eager("desk")
    if fold is None or "desk_fold" in store.errors:
        return None
    return fold.candidates(), {eid: list(answers) for eid, answers in fold.answers.items() if answers}


def open_set(store):
    """What every Desk reader judges, as (asks, {ask id: answers in log order}): `fold_set`, else the log's own all-arc read (Store.cold,
    never under the store's lock), else, with no cold reader (the Store then evicts nothing, so the hot events are complete), the hot
    events. A SQL raise reaches the reader: never an empty Desk."""
    with store.lock:
        got, cold = fold_set(store), store.cold
        events = store.all_events() if got is None and cold is None else None
    if got is not None:
        return got
    return cold.jake_asks_all() if cold is not None else _asks_to_jake(events)


ASK_LOCK = threading.Lock()     # one chair or guest ask at a time from numbering through record, so two never take the same tag


def retag(store, items):
    """A decision ask to the owner's items, numbered on the Desk's own count (owner 1220942, revw3 room:1221311): each item
    keeps its letter, text, options and order, and takes the next number above the highest OPEN tag of that letter on the
    Desk (D1 again when the Desk has none open). Hold ASK_LOCK from this call through the record. -> the items, retagged.
    The open set is `open_set`'s."""
    top = open_tops(desk_rows(*open_set(store)))
    out = []
    for item in items:
        top[item[0]] += 1
        out.append(f"{item[0]}{top[item[0]]}:{item.partition(':')[2]}")
    return out


def item_tags(items):
    """The tags of ask_items-checked item lines, in order: what an ask's return echoes."""
    return [item.partition(":")[0] for item in items]


def build_answered(events, arc, limit):
    """The Desk's answered view (phase 14, oc room:124717): every closed item of an ask to `jake` on `arc`, whether the
    ask is fully closed or still partly open, newest answer first. Closed means what build_desk means, since both read
    _ask_row. Read-only. -> (at most `limit` rows, each the ask's row with its one `item` in place of `items`, total)."""
    return _answered_rows(*_asks_to_jake(events), arc, limit)


def answered_view(log, arc, limit):
    """build_answered off the log's jake_asks and answer_refs (L2a): the same rows, order and total, from only the arc's
    asks to the owner and their answers instead of every event. The judgment (_ask_row, answered, closes) is the same code."""
    asks, answers = log.jake_asks(arc)
    return _answered_rows(asks, answers, arc, limit)


def served_answered(store, log, arc, limit):
    """The Desk's answered view as the route serves it: the log's (answered_view), which still holds every ask and answer once the
    Store has evicted its copies. With no log (a no-room server, tests) nothing is evicted, so the Store's own events
    (build_answered) are the whole view. A SQL raise propagates: the route fails, never an empty list."""
    if log is None:
        return build_answered(store.all_events(), arc, limit)
    return answered_view(log, arc, limit)


def _answered_rows(asks, answers, arc, limit):
    out = []
    for ev in asks:
        if ev.get("arc") != arc or not on_desk(ev):
            continue
        row = _ask_row(ev, answers)
        head = {k: v for k, v in row.items() if k not in ("items", "open")}
        out += [dict(head, item=it) for it in row["items"] if it["answer"]]
    # Log order: every answer is a room event, room:<rowid>, and ts has one-second ties.
    out.sort(key=lambda r: int(r["item"]["answer"]["id"].partition(":")[2]), reverse=True)
    return out[:limit], len(out)
