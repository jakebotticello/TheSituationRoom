"""OC continuity, from the ROOM LOG (oc#96 slice 1: oc g59 room:41214/41262/41345/41417, cxc2 room:41233/41440).

A chair records only the judgment the log can't hold, with `room.note`: a ruling, its why and its refs, or "no material
change" (`none`). A note that carries `canon` marks an OC's promotion of settled rulings into canon. Everything else is
PROJECTED, in memory, from the events the store already holds, the way board.build_board folds the board. Nothing here
is written that the log can't regenerate: a store rebuilt by db.replay projects the same thing.

    project(store, arc)          {cursor, rows, rulings, jake, promoted}: the live handoff table (the arc's open board
                                 items and due reviews) and the rulings and the owner's words since the last promotion
    render(p, chair, g, next)    the handoff document, from one projection: a short action doc, never over HANDOFF_BYTES
    digest(p, chair, g)          an OC generation's PROPOSED changelog digest, its notes in full
    boot_slice(store, arc)       an OC occupant's boot read: the newest notes and the owner's words, capped by count and bytes
    seat_slice(store, arc, c)    any other chair's boot read: its own notes
    handoff_doc(...)             the seam: render into the chair's own _scratch/handoff/ (an OC's with its digest), and
                                 flag a non-OC generation that left no note, loudly, never as a block
    snapshot(...)                the same render at an OC compaction

A persisted projection is deferred (oc room:41417): HOME this module, TRIGGER a measured render over 1 s.
"""
import os
import re

from . import board, canon, chair_tmp, config, db, directives, phase_check, projections, prompts, reviews, roles, roomconfig, steward, voice
from .phases import BOARD_KEY
from .roles import is_owner
from .store import StoreError


def _same(a, b):
    """One chair's notes and manifests: equal names, or the Steward room's `oc` and its `stew` (roomconfig.canonical_chair). This is
    the one place a right follows the rename: `stew` may retire and read the notes `oc` wrote. It holds in the steward room only."""
    return roomconfig.canonical_chair(a) == roomconfig.canonical_chair(b)

EVENT = "note"
TEMP_EVENT = "temp_block"      # P23-269 S3b: one per non-OC (chair, generation), written by handoff_temp.settle before the manifest
TEMP_BYTES = 1536              # the rendered Temp block's share of ROWS_BYTES
FLAG = "⚠ no notes recorded this generation"
SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")
ROOM_ID = re.compile(r"^room:\d+$")
OPEN = ("tobuild", "deferred")


class LedgerError(ValueError):
    """A note the room refuses. The message names what is wrong."""


# ---- the note --------------------------------------------------------------------------------------------------------
def _room_ids(name, ids):
    if not isinstance(ids, list) or not ids or not all(isinstance(s, str) and ROOM_ID.fullmatch(s) for s in ids):
        raise LedgerError(f"{name} must be a non-empty list of room:N note ids")
    return ids


def check(args, cap=None):
    """The note tool's arguments -> (meta, refs). LedgerError, by name, for anything else. `cap`: the row's characters,
    ruling and why together (the chair's own cap, config.ROW_CHARS*); a row over it is refused, never cut."""
    refs = args.get("refs", [])
    if not isinstance(refs, list) or not all(isinstance(r, str) and r.strip() for r in refs):
        raise LedgerError("refs must be a list of room ids or shas")
    if "none" in args:
        if args["none"] is not True:
            raise LedgerError("none takes only true: it means no material change")
        extra = [k for k in ("ruling", "why", "canon", "supersedes", "retire", "jake_needed") if k in args]
        if extra:
            raise LedgerError(f"none: true stands alone; drop {extra}")
        return {"none": True}, refs
    if "retire" in args:                        # a tombstone: the rows leave the views, and stay in the log and `rows history`
        extra = [k for k in ("ruling", "why", "canon", "supersedes", "jake_needed") if k in args]
        if extra:
            raise LedgerError(f"retire stands alone; drop {extra}")
        ids = _room_ids("retire", args["retire"])
        return ({"ruling": "retired " + ", ".join(ids), "why": "", "supersedes": ids, "retire": True},
                list(dict.fromkeys([*ids, *refs])))
    ruling, why, sha = args.get("ruling"), args.get("why", ""), args.get("canon")
    if not isinstance(ruling, str) or not ruling.strip():
        raise LedgerError("a note is one concise line: a ruling (refs, why optional), or none: true")
    if not isinstance(why, str):
        raise LedgerError("why must be a string")
    if not refs:
        raise LedgerError("a ruling needs at least one ref (room:N or a sha) as its evidence")
    size = len(ruling.strip()) + len(why.strip())
    if cap is not None and size > cap:
        raise LedgerError(f"the row is {size} characters, over your {cap} (ruling and why together): one concise line")
    meta = {"ruling": ruling.strip(), "why": why.strip()}
    if sha is not None:
        if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            raise LedgerError("canon must be the promoting commit's sha (7 to 64 lowercase hex)")
        meta["canon"] = sha
    if "supersedes" in args:
        # oc#111 2b (oc room:62243, cxc2 62232): explicit only, never inferred from refs, and each one is also a ref.
        sup = _room_ids("supersedes", args["supersedes"])
        if set(sup) - set(refs):
            raise LedgerError(f"supersedes names {sorted(set(sup) - set(refs))} without it in refs")
        meta["supersedes"] = sup
    if "jake_needed" in args:
        ids = args["jake_needed"]       # approval ids; mcp.note_write resolves them to {approval, call_sha256} for an OC
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i.strip() for i in ids):
            raise LedgerError("jake_needed must be a non-empty list of approval ids")
        meta["jake_needed"] = list(dict.fromkeys(i.strip() for i in ids))
    return meta, refs


def owned(store, chair, arc, ids):
    """Each of `ids` is a note of `chair`'s in `arc`, any generation of that chair: the line a successor may retire
    (oc room:133298). Anyone else's row, another arc's row or a non-note is refused by name."""
    got = _hydrate(store, ids)
    events = [got.get(i) for i in ids]
    bad = [i for i, e in zip(ids, events) if not e or e.get("arc") != arc or (e.get("meta") or {}).get("event") != EVENT
           or not _same(e["meta"].get("chair"), chair)]
    if bad:
        raise LedgerError(f"supersedes and retire take only your own notes in this arc; not yours: {bad}")


def record(log, store, frm, chair, generation, arc, meta, refs, roles=()):
    """A system line, as a board op is: a note is the record, never mail, so it wakes nobody. `roles`: the roles the
    chair holds now, kept on the row so a cohort view (all ENG) finds it across chairs and generations."""
    body = ("note: no material change" if meta.get("none") else
            f"note: {meta['ruling']}" + (f" (canon {meta['canon']})" if meta.get("canon") else ""))
    return db.record(log, store, frm=frm, to=["room"], kind="system", arc=arc, body=body, refs=refs,
                     meta=dict(meta, event=EVENT, chair=chair, generation=generation, roles=list(roles)))


# ---- the projection --------------------------------------------------------------------------------------------------
def _rowid(ev):
    src = ev.get("source") or {}
    return src.get("rowid") if src.get("type") == "room" and isinstance(src.get("rowid"), int) else None


def _after(ev, mark):
    """Whether `ev` is newer than the promotion `mark` (its note): by rowid in the room's own log, by time for a relay
    file, which has no rowid."""
    if mark is None:
        return True
    r = _rowid(ev)
    return r > _rowid(mark) if r is not None else (ev.get("ts") or "") > (mark.get("ts") or "")


def _note_row(e):
    m = e["meta"]
    return {"id": e["id"], "ts": e.get("ts"), "from": e.get("from"), "chair": m.get("chair"),
            "generation": m.get("generation"), "roles": list(m.get("roles") or []),
            "none": bool(m.get("none")), "ruling": m.get("ruling"), "why": m.get("why") or "", "canon": m.get("canon"),
            "refs": list(e.get("refs") or []), "supersedes": list(m.get("supersedes") or []),
            "retire": bool(m.get("retire"))}


class _Notes(projections.Eager):
    """Each arc's notes, first sight first, as the fields a reader picks rows by. The text (ruling, why, refs, ts, from)
    stays in the log, so the Store may drop a note's dict (P55-3 rank 3); `_fill` reads it back for the rows shown."""

    def __init__(self, store):
        self.by_arc = {}
        self._shared = {}                       # one copy of each repeated arc, chair and roles tuple

    def prepare(self, e):
        m = projections.meta_of(e)
        ident, arc, chair, generation = e["id"], e.get("arc"), m.get("chair"), m.get("generation")
        held, none, retire = tuple(m.get("roles") or ()), bool(m.get("none")), bool(m.get("retire"))
        canon_sha, supersedes = m.get("canon"), tuple(m.get("supersedes") or ())
        hash((ident, arc, chair, generation, held, canon_sha, supersedes))

        def apply():
            one = self._shared.setdefault
            self.by_arc.setdefault(one(arc, arc), []).append(
                (ident, one(chair, chair), generation, one(held, held), none, retire, canon_sha, supersedes))
        return apply


def _notes(store):
    return projections.fold(store, "notes", ("event", EVENT), _Notes).by_arc


def _meta_row(rec):
    """A note row without its text. A reader that shows a row and skips `_fill` gets a KeyError, never a blank."""
    ident, chair, generation, held, none, retire, canon_sha, supersedes = rec
    return {"id": ident, "chair": chair, "generation": generation, "roles": list(held), "none": none, "retire": retire,
            "canon": canon_sha, "supersedes": list(supersedes)}


def _arc_notes(store, arc):
    """The arc's note rows, oldest first, without their text: project()['notes'] before any `_fill`."""
    with store.lock:
        return [_meta_row(r) for r in _notes(store).get(arc, ())]


def _chair_notes(store, chair, generation):
    """One (chair, generation)'s note rows in every arc, without their text."""
    with store.lock:
        return [_meta_row(r) for recs in _notes(store).values() for r in recs if r[1] == chair and r[2] == generation]


def _hydrate(store, ids):
    """{id: event} for `ids`, from memory or the log. An id the Store knows and the log no longer holds raises by name,
    never a shorter answer; an id it never saw is left out."""
    got = store.get_many(ids)
    lost = [i for i in ids if i not in got and store.known(i)]
    if lost:
        raise StoreError(f"the log no longer holds {lost}")
    return got


def _fill(store, rows):
    """Add its text to each row in `rows`, by one read. -> rows."""
    got = _hydrate(store, [r["id"] for r in rows])
    for r in rows:
        r.update(_note_row(got[r["id"]]))
    return rows


def _num(row):
    return int(row["id"][5:])


def _peer_row(e):
    """A vendor_prompt row filed as the owner's before oc#288 that is really a peer session's message: its text is sorted by
    prompts.peer, the only classifier. A row filed since carries origin_kind, and a peer one is a room system line the caller
    has already dropped, so a row with an origin (a human quoting an envelope) is the owner's. Other events are never touched."""
    meta = e.get("meta") or {}
    return (meta.get("event") == prompts.EVENT and "origin_kind" not in meta
            and prompts.peer(e.get("body") or "") is not None)


def _project_notes(store, notes, upto, own):
    """project()'s share of the note rows -> (rows at or before `upto`, the promoted note's event or None, rulings)."""
    if upto is not None:
        notes = [n for n in notes if _num(n) <= upto]
    mark = next((n for n in reversed(notes) if n["canon"]), None)
    # read back whole: the owner's words are compared against its rowid, or its ts for a relay file
    promoted = _hydrate(store, [mark["id"]])[mark["id"]] if mark else None
    rulings = [n for n in notes if not n["none"] and not n["canon"] and (mark is None or _num(n) > _num(mark))]
    if own:
        _fill(store, [n for n in notes if (n["chair"], n["generation"]) == own])
    return notes, promoted, rulings


def project(store, arc, upto=None, relay=None, own=None):
    """The projection of one snapshot of the store (see the module doc). Pure: the same events give the same result.
    `upto`: a handoff's high-water rowid; only room events at or before it count, so a review minutes later reads the
    rows the chair handed off, not the ones since. A relay file has no rowid, and its own `ts` is the author's, not its
    arrival: it counts only when its id is in `relay`, the ids the manifest recorded as visible then (cxqc F1).
    `notes` and `rulings` come without their text; `own`, a (chair, generation), gets its notes' text."""
    with store.lock:
        events, notes = store.all_events(), _arc_notes(store, arc)
    notes, promoted, rulings = _project_notes(store, notes, upto, own)
    if upto is not None:
        events = [e for e in events if (_rowid(e) <= upto if _rowid(e) is not None
                                        else relay is None or e["id"] in relay)]
    here = [e for e in events if e.get("arc") == arc]
    cursor = max(filter(None, map(_rowid, events)), default=0)
    boardev = [e for e in events if (e.get("meta") or {}).get("event") == "board" and _rowid(e) is not None]
    last, touched = {}, {}
    for e in sorted(boardev, key=lambda e: _rowid(e)):
        last[e["meta"]["key"]] = e
        touched.setdefault(e["meta"]["key"], set()).add((e.get("from"), e["meta"].get("generation")))
    rows = [{"item": it["key"], "lede": it.get("lede") or "", "state": it["section"], "owner": it["owner"],
             "evidence": last[it["key"]]["id"] if it["key"] in last else "", "next": it.get("trigger") or "",
             "touched": touched.get(it["key"], set()), "at": _rowid(last[it["key"]]) if it["key"] in last else 0,
             "temp_path": it.get("temp_path"), "temp_blocker": it.get("temp_blocker")}
            for b in board.build_board(boardev)["boards"] if b["arc"] == arc
            for it in b["items"] if it["section"] in OPEN]
    rows.sort(key=lambda r: (OPEN.index(r["state"]), r["item"]))
    rows += [{"item": f"review {d['review_id']} {d['file']}", "lede": d["path"], "state": "due", "owner": d.get("seat"),
              "evidence": d["sha"][:16], "next": "the reviewer's result", "touched": set(), "at": 0}
             for d in reviews.project(events, arc)["due"]]
    said = sorted((e for e in here if e.get("from") == "jake" and e.get("kind") != "system" and _after(e, promoted)
                   and not _peer_row(e)),
                  key=lambda e: (e.get("ts") or "", _rowid(e) or 0))       # a rowid, never the id's text: room:10 < room:9
    jake = [{"id": e["id"], "ts": e.get("ts"), "body": e.get("body") or ""} for e in said]
    return {"arc": arc, "cursor": cursor, "rows": rows, "rulings": rulings, "jake": jake,
            "promoted": _note_row(promoted) if promoted else None,
            "notes": notes,
            "temp": [e["meta"] for e in here if (e.get("meta") or {}).get("event") == TEMP_EVENT]}


# ---- rendering -------------------------------------------------------------------------------------------------------
def _cell(s):
    return str(s if s is not None else "").replace("|", "\\|").replace("\n", " ")


def _ruling(r):
    who = f"{r['from']} g{r['generation']}" if r.get("generation") is not None else str(r["from"])
    if r["none"]:
        return f"- {r['id']} · {who} · no material change"
    sup = f" · supersedes {', '.join(r['supersedes'])}" if r.get("supersedes") else ""
    why = f" — {r['why']}" if r["why"] else ""
    return f"- {r['id']} · {who} · {r['ruling']}{why} · refs {', '.join(r['refs'])}{sup}"


def _capped(items, n, cap, line):
    """The newest `n` items whose lines fit `cap` bytes (the newest always shows), oldest first. -> (lines, older)."""
    out, used = [], 0
    for it in reversed(items[-n:] if n else []):
        text = line(it)
        size = len(text.encode("utf-8")) + 1
        if out and used + size > cap:
            break
        out.append(text)
        used += size
    return list(reversed(out)), len(items) - len(out)


def _jake(j):
    return f"- {j['id']} · {j['ts']} · jake\n  " + j["body"].strip().replace("\n", "\n  ")


def _words(p, n, cap):
    since = f"since {p['promoted']['id']}" if p["promoted"] else "no canon promotion recorded yet"
    lines, older = _capped(p["jake"], n, cap, _jake)
    head = f"## The owner's words, {since} ({len(lines)} shown, {older} older: `log from=jake`)"
    return [head, *(lines or ["(none)"])]


def clip(s, n=None):
    """One table cell cut to `n` characters (NOTE_LINE_CHARS): the handoff document's line, and drift's section."""
    n = config.NOTE_LINE_CHARS if n is None else n
    s = _cell(s)
    return s if len(s) <= n else s[:n - 1] + "…"


def _fit(items, cap, line, ident):
    """The lines of `items`, in order, that fit `cap` bytes together. Unlike _capped, a line alone over the cap never
    gets in (cxc2 room:73676). -> (lines, ids of lines alone over the cap, count left out for room)."""
    out, over, used = [], [], 0
    for it in items:
        size = len(line(it).encode("utf-8")) + 1
        if size > cap:
            over.append(ident(it))
        elif used + size <= cap:
            out.append(line(it))
            used += size
    return out, over, len(items) - len(out) - len(over)


POINTER_BYTES = 512                            # an omitted-pointer line, charged to its own section's quota


def _omitted(what, over, rest, where):
    """The pointer to what a section left out, never over POINTER_BYTES: an item's id is chair text (a review's file),
    so it is cut here rather than trusted (Fable F11 on continuity)."""
    if not over and not rest:
        return []
    ids = f" ({', '.join(over[:5])}{', …' if len(over) > 5 else ''} over its quota alone)" if over else ""
    line = f"- {len(over) + rest} {what} omitted: {where}{ids}"
    return [line.encode("utf-8")[:POINTER_BYTES].decode("utf-8", "ignore")]


def check_next(next_):
    size = len(next_.encode("utf-8"))
    if size > config.NEXT_BYTES:
        raise LedgerError(f"next is {size} bytes, over {config.NEXT_BYTES}: put the detail in a note, or in a doc in "
                          "your scratch that next points at")


def _temp_block(p, chair, generation):
    """-> (the `## Temp` lines, their bytes): what the room measured of this generation's own temp at its handoff (handoff_temp), from the
    logged temp_block event, so the same events render the same bytes. Cut to TEMP_BYTES; empty without an event (an OC, a doc= file)."""
    ev = next((m for m in reversed(p.get("temp") or []) if m.get("chair") == chair and m.get("generation") == generation), None)
    if ev is None:
        return [], 0
    body = [f"- {clip(chair_tmp.describe(pl), 240)}" for pl in ev["places"]] or ["- no temp root"]
    if ev.get("pad") != "found":
        body.append(f"- session scratchpad: {'several, none picked' if ev.get('pad') == 'several' else 'none found'}")
    head = "## Temp (measured by the room at handoff; lstat only, no link followed)"
    kept, over, rest = _fit(body, TEMP_BYTES - POINTER_BYTES - len(head.encode("utf-8")) - 16, str, lambda s: s[:40])
    lines = [head, *kept, *_omitted("temp lines", over, rest, f"`log kind=system q=temp_block` for {chair}"), ""]
    return lines, len("\n".join(lines).encode("utf-8")) + 1


def temp_block_of(store, chair, generation):
    """The (chair, generation)'s temp_block event, or None: handoff_temp.settle's reuse key."""
    return next((e for e in store.bucket(("event", TEMP_EVENT))
                 if e["meta"].get("chair") == chair and e["meta"].get("generation") == generation), None)


def own_note_texts(store, chair, generation):
    """Each note this chair's generation recorded, ruling and why in one string: where a temp disposition may be written."""
    return [f"{n['ruling'] or ''} {n['why']}" for n in _fill(store, _chair_notes(store, chair, generation))]


def render(p, chair, generation, next_, flag=False, changelog=None, drift=None):
    """The handoff document from one projection: a short action doc (note 73581, cxc2 73676). Next, this generation's
    notes one line each, and the open board rows the chair owns or touched this generation, each section cut to its
    quota, so it never passes config.HANDOFF_BYTES. The arc's rulings and the owner's words are the OC boot slice's, and the
    whole board is room.board's; the doc points there. No wall clock: the log cursor dates it, so the same events
    render the same bytes. `drift`: P13-6's (head, lines) review section, under Next; its DRIFT_BYTES come out of the
    rows quota."""
    check_next(next_)
    phase_lines, phase_bytes = [], 0
    if "phase_check" in p:
        phase_text = "## " + phase_check.summary(p["phase_check"],
                                                f"manifest {p['phase_manifest']}, cursor room:{p['cursor']}",
                                                limit=1024 - 4, attention_only=True)
        phase_lines = [phase_text, ""]
        phase_bytes = len((phase_text + "\n\n").encode("utf-8"))
    review = []
    if drift:
        head, items = drift
        cap = config.DRIFT_BYTES - POINTER_BYTES - len(head.encode("utf-8")) - 1
        kept, d_over, d_rest = _fit(items, cap, str, lambda s: s[:40])
        review = [head, *kept, *_omitted("review lines", d_over, d_rest, f"the room's say to {chair} that filed this"),
                  ""]
    temp_lines, temp_bytes = _temp_block(p, chair, generation)
    gone = {i for n in p["notes"] for i in n["supersedes"]}
    mine = [n for n in p["notes"] if n["chair"] == chair and n["generation"] == generation and n["id"] not in gone
            and not n["retire"]]
    rows = sorted((r for r in p["rows"] if r["owner"] == chair or (chair, generation) in r["touched"]),
                  key=lambda r: -r["at"])
    notes, n_over, n_rest = _fit(list(reversed(mine)), config.NOTES_BYTES - POINTER_BYTES,
                                 lambda n: f"- {n['id']} · " + ("no material change" if n["none"] else
                                                               f"{clip(n['ruling'])} · refs {clip(', '.join(n['refs']))}"),
                                 lambda n: n["id"])
    lines, r_over, r_rest = _fit(rows, config.ROWS_BYTES - POINTER_BYTES - (config.DRIFT_BYTES if drift else 0) - phase_bytes - temp_bytes,
                                 lambda r: f"- {r['item']} {clip(r['lede'])} · {r['state']} · {r['owner']} · "
                                           f"{r['evidence']}" + (f" · next: {clip(r['next'])}" if r["next"] else "")
                                           + (f" · temp {clip(r['temp_path'])} " + (f"OC-HELD: {clip(r['temp_blocker'])}" if r["temp_blocker"]
                                                                                    else "OPEN") if r.get("temp_path") else ""),
                                 lambda r: r["item"])
    out = [f"# Room handoff · {chair} g{generation} · {p['arc']} · log cursor room:{p['cursor']}"]
    if flag:
        out.append(f"{FLAG}: {chair} g{generation} recorded no `note` (a ruling or none: true) before handing off.")
    out += ["Rendered by the room from its log (oc#96). Every line cites its source; nothing here is state the log "
            "doesn't hold."]
    if changelog:
        out.append(f"Proposed changelog digest: {changelog}. OC edits it into canon/changelog/; the Desk commits.")
    out += ["", f"## Next, from {chair}", next_.strip(), "", *review, *phase_lines, *temp_lines,
            f"## Notes this generation ({len(notes)} of {len(mine)}, newest first)", *(notes or ["(none)"]), "",
            f"## Open board rows {chair} owns or touched this generation ({len(lines)} of {len(rows)}, newest first)",
            *(lines or ["(none)"]), "", "## Elsewhere",
            *_omitted("notes", n_over, n_rest, f"`log kind=system q=note:` from {chair}"),
            *_omitted("rows", r_over, r_rest, f"`board op=show owner={chair}`"),
            "- the whole board: `board op=show`; the arc's rulings: `log kind=system q=note:`; the owner's words: "
            "`log from=jake`; standing orders and current goals: in your boot context, `directive op=list` live"]
    text = "\n".join(out) + "\n"
    size = len(text.encode("utf-8"))
    if size > config.HANDOFF_BYTES:                # the quotas make this unreachable; the bound is asserted, not hoped
        raise LedgerError(f"the rendered handoff is {size} bytes, over {config.HANDOFF_BYTES}")
    return text


def digest(p, chair, generation):
    """An OC generation's PROPOSED changelog digest: its notes in full. The daemon never writes canon/changelog/ (cxc2
    room:73572): notes are judgments, not a list of what changed, so OC edits this and the Desk commits it."""
    mine = [n for n in p["notes"] if n["chair"] == chair and n["generation"] == generation]
    out = [f"# PROPOSED changelog digest · {chair} g{generation} · {p['arc']} · log cursor room:{p['cursor']}",
           "OC edits this into canon/changelog/ and the Desk commits it. It lists this generation's notes, not every "
           "file that changed.", ""]
    for n in mine:
        if n["none"]:
            out.append(f"- {n['id']} · no material change")
            continue
        extra = "".join(f" · {k} {', '.join(v) if isinstance(v, list) else v}"
                        for k, v in (("supersedes", n["supersedes"]), ("canon", n["canon"])) if v)
        out.append(f"- {n['id']} · {n['ruling']}\n  why: {n['why']}\n  refs {', '.join(n['refs'])}{extra}")
    return "\n".join(out if mine else [*out, "(none)"]) + "\n"


def boot_slice(store, arc, notes=None, jake=None, cap=None):
    """An OC occupant's boot read: its arc's newest notes (less any a note's `supersedes` retired, counted in the header)
    and the owner's words since the last promotion, each capped by
    count, the words by bytes too, with the cursor to page older (cxc2 room:41253)."""
    notes = config.CONTEXT_NOTES if notes is None else notes
    jake = config.CONTEXT_JAKE if jake is None else jake
    cap = config.CONTEXT_BYTES if cap is None else cap
    p = project(store, arc)
    gone = {i for n in p["notes"] for i in n["supersedes"]}
    live = [n for n in p["notes"] if n["id"] not in gone and not n["retire"]]
    _fill(store, live[-notes:] if notes else [])
    shown, older = _capped(live, notes, cap, _ruling)
    out = [f"# Room context · {arc} · log cursor room:{p['cursor']}",
           "The room's projection of its log (oc#96): the owner's standing orders and the current goals, whole; the newest notes; "
           "then the owner's words since the last canon promotion.",
           "", directives.render(directives.events_of(store), arc), *voice.boot_lines(), f"## Notes ({len(shown)} shown, {len(p['notes']) - len(live)} superseded, {older} older: "
               "`log kind=system q=note:`)", *(shown or ["(none)"]), ""]
    out += _words(p, jake, cap)
    return "\n".join(out) + "\n"


def seat_slice(store, arc, chair):
    """Any other chair's boot read (note 73581): its own newest notes across generations, capped like an OC's; None when
    it has none, so its manifest gains no empty READ."""
    p = project(store, arc)
    gone = {i for n in p["notes"] for i in n["supersedes"]}
    live = [n for n in p["notes"] if _same(n["chair"], chair) and n["id"] not in gone and not n["retire"]]
    # P23-6A: the Steward's reviewer never boots onto other chairs' rows, which can carry the primary's view of a read.
    since = [] if steward.is_steward_room() and chair == steward.REVIEWER else _since(store, arc, chair)
    if not live and not since:
        return None
    _fill(store, live[-config.CONTEXT_NOTES:] if config.CONTEXT_NOTES else [])
    shown, older = _capped(live, config.CONTEXT_NOTES, config.CONTEXT_BYTES, _ruling)
    out = [f"# Room context · {chair} · {arc} · log cursor room:{p['cursor']}",
           f"Your seat's own notes, newest last ({len(shown)} shown, {older} older: `rows chair={chair}`).", "", *shown]
    return "\n".join(out + since) + "\n"


def _since(store, arc, chair):
    """A successor's catch-up: the arc's rows by OTHER chairs after its predecessor's handoff cursor (the manifest), newest
    last, capped, pointing at `rows` for the rest. [] with no manifest or nothing new."""
    m = manifest_of(store, chair)
    if m is None:
        return []
    after = m["meta"]["cursor"]
    fresh = [r for r in reversed(rows_view(store, arc, limit=ROWS_MAX)["rows"])
             if not _same(r["chair"], chair) and int(r["id"][5:]) > after]
    shown, older = _capped(fresh, config.CONTEXT_NOTES, config.CONTEXT_BYTES,
                           lambda r: f"- {r['id']} · {r['chair']} · {r['kind']} · {r['text']}")
    if not shown:
        return []
    return ["", f"## Since your predecessor's handoff, room:{after} ({len(shown)} shown, {older} older: `rows`)", *shown]


def boot_context(store, arc, chair=None, log=None):
    """The boot slice for a manifest, never raising (oc g61 room:43357): an OC's arc-wide slice, or with `chair` that
    seat's own. A failed render must not stop a chair from booting, so the file says why instead, and the chair reads
    that."""
    try:
        return boot_slice(store, arc) if chair is None else seat_slice(store, arc, chair)
    except Exception as e:                     # noqa: BLE001 — said in the file the chair reads, never raised into a spawn
        if log is not None:
            try:
                db.record(log, store, frm="room", to=["room"], kind="system", arc=arc,
                          body=f"boot context unavailable for {chair or 'OC'}: {type(e).__name__}: {e}",
                          meta={"event": "context_unavailable", "chair": chair})
            except Exception:                  # noqa: BLE001 — a failed diagnostic must not block the boot
                pass
        return f"# Room context · {arc}\ncontext unavailable: {type(e).__name__}: {e}\n"


# ---- change rows, the handoff manifest and the row views (oc#188; oc room:133186, 133312) -----------------------------
CHANGE, LANDED, MANIFEST = "change", "change_landed", "handoff_manifest"


class _Manifests(projections.Eager):
    """Each chair's handoff manifests, oldest first, as (id, generation, cursor): the fields the readers below pick by, never the
    event (a manifest carries a phase snapshot, ~55 KB). The Store may evict a manifest's dict; manifest_of reads it back from SQLite."""

    def __init__(self, store):
        self.by_chair = {}

    def prepare(self, e):
        m = projections.meta_of(e)
        chair, rec = roomconfig.canonical_chair(m.get("chair")), (e["id"], m.get("generation"), m.get("cursor"))
        hash(chair)
        return lambda: self.by_chair.setdefault(chair, []).append(rec)


def _manifests(store, chair):
    """The chair's manifest records, newest first (the Steward room's `oc` and `stew` are one chair: _same)."""
    return reversed(projections.fold(store, "manifests", ("event", MANIFEST), _Manifests)
                    .by_chair.get(roomconfig.canonical_chair(chair), ()))
ROWS_MAX = 50
RELAY_SEEN = 300                 # a manifest keeps the newest this many relay ids; the projection reads the owner's words only


def check_change(args):
    """The `change` record's arguments -> meta: one concise line tied to a work item (key) and/or files."""
    line, key, files = args.get("line"), args.get("key", ""), args.get("files", [])
    if not isinstance(line, str) or not line.strip():
        raise LedgerError("a change row is one concise line")
    if len(line.strip()) > config.CHANGE_CHARS:
        raise LedgerError(f"the line is {len(line.strip())} characters, over {config.CHANGE_CHARS}: one concise line")
    if not isinstance(key, str) or len(key) > 80:
        raise LedgerError("key is the work item (a board key), at most 80 characters")
    if not isinstance(files, list) or len(files) > 20 or not all(isinstance(f, str) and 0 < len(f) <= 200 for f in files):
        raise LedgerError("files is a list of at most 20 paths")
    if not key.strip() and not files:
        raise LedgerError("a change row names its work item (key) or its files")
    if key.strip() and not BOARD_KEY.fullmatch(key.strip()):
        raise LedgerError(f"key {key.strip()!r} is not a board key; the work item is <owner>#<n>, like oc#12")
    return {"line": " ".join(line.split()), "key": key.strip(), "files": files}


def record_change(log, store, chair, generation, arc, roles, meta):
    return db.record(log, store, frm=chair, to=["room"], kind="system", arc=arc, body=f"change: {meta['line']}",
                     meta=dict(meta, event=CHANGE, chair=chair, generation=generation, roles=list(roles)))


def land(log, store, by, arc, sha, rows):
    """The Desk's join of change rows to the commit that landed them; the last landing of a row wins."""
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        raise LedgerError("sha must be the landed commit's sha (7 to 64 lowercase hex)")
    ids = _room_ids("rows", rows)
    known = {e["id"] for e in store.bucket(("event", CHANGE)) if e.get("arc") == arc}
    if set(ids) - known:
        raise LedgerError(f"rows are change rows of this arc; not found: {sorted(set(ids) - known)}")
    return db.record(log, store, frm=by, to=["room"], kind="system", arc=arc, body=f"landed {sha[:12]}: {len(ids)} rows",
                     refs=ids, meta={"event": LANDED, "sha": sha, "rows": ids})


AWAITING = "awaiting_proof"


def await_proof(log, store, by, arc, a, phase_service):
    """P37-12 (orch#294): one OC or DESK attestation that the landing `landing` (a LANDED event id, with its `sha`) is built and
    waits on a live observation, so a handoff's reconcile window stops listing exactly that landing for `item`. It is NOT a check,
    a defer or a phase pass: the item stays open, its acceptance is untouched, and a LATER landing of the same key still blocks.
    Suppression is KEY-granular, like _cleared: it drops the row, so a board key two ledger items share clears for both when one is
    awaited (a different key in the same landing stays listed). Refused by name: a landing or sha the arc does not hold, an item
    that is unknown, not open or holds none of the landed rows' keys, a landing that is no longer the newest of any of the item's
    rows (a re-landing since: it would clear nothing), a boot that is not recorded or not newer than the landing, and an empty observation or trigger. Named residual: the boot
    is proved by ORDER only (the boot event carries no installed sha), so a wrong boot is one stale window entry, never a pass."""
    if phase_service is None:
        raise LedgerError("the phase ledger is not running on this daemon")
    for field in ("observation", "trigger"):
        if not isinstance(a.get(field), str) or not a[field].strip():
            raise LedgerError(f"{field} is empty: name what is owed and what promotes it")
    landing = next((e for e in store.bucket(("event", LANDED)) if e["id"] == a.get("landing") and e.get("arc") == arc), None)
    if landing is None:
        raise LedgerError(f"{a.get('landing')!r} is not a landing of this arc")
    if a.get("sha") != landing["meta"]["sha"]:
        raise LedgerError(f"sha {a.get('sha')!r} is not the sha of {landing['id']} ({landing['meta']['sha']})")
    from . import ledger_tools
    view = phase_service.snapshot(include_board_keys=True)
    found = next(((p["id"], i) for p in view["phases"] for i in p["observations"] if i["item_id"] == a.get("item")), None)
    if found is None:
        raise LedgerError(f"unknown item {a.get('item')!r}")
    pid, item = found
    if ledger_tools.state_of(ledger_tools.states(view).get((pid, item["acceptance"]))) != "open":
        raise LedgerError(f"item {item['item_id']} is not open: a landing awaits proof only on an open item")
    landed = set(landing["meta"].get("rows") or [])
    mine = set(item.get("board_keys") or ())
    keyed = [(c["id"], c["key"]) for c in change_rows(store, arc) if c["id"] in landed and c["key"]]
    named = [r for r, k in keyed if k in mine]      # the named item's rows only: another item's key in a mixed landing stays listed
    if not named:
        raise LedgerError(f"item {item['item_id']} holds none of the landed rows' keys {sorted({k for _, k in keyed})}")
    newest = {r: e["id"] for e in store.bucket(("event", LANDED)) if e.get("arc") == arc for r in e["meta"].get("rows") or []}
    rows = [r for r in named if newest.get(r) == landing["id"]]     # a row re-landed since is no longer this landing's to clear
    if not rows:
        raise LedgerError(f"{landing['id']} is not the newest landing of any of item {item['item_id']}'s rows: await the newer landing")
    boot = next((e for e in store.bucket(("event", "boot")) if e["meta"].get("boot_id") == a.get("boot")), None)
    if boot is None:
        raise LedgerError(f"boot {a.get('boot')!r} is not a recorded boot")
    if _rowid(boot) <= _rowid(landing):
        raise LedgerError(f"boot {a.get('boot')!r} is not newer than {landing['id']}: it cannot be the install of that landing")
    return db.record(log, store, frm=by, to=["room"], kind="system", arc=arc, refs=[landing["id"]],
                     body=f"awaiting proof: {landing['id']} {landing['meta']['sha'][:12]} on {item['item_id']}",
                     meta={"event": AWAITING, "landing": landing["id"], "sha": landing["meta"]["sha"], "rows": rows,
                           "item": item["item_id"], "boot": a["boot"], "observation": a["observation"].strip(),
                           "trigger": a["trigger"].strip()})


def change_rows(store, arc):
    """The arc's change rows, oldest first, each with the sha that landed it ('' until then)."""
    return fold_change_rows(store.bucket(("event", CHANGE)), store.bucket(("event", LANDED)), arc)


def fold_change_rows(changes, landings, arc):
    """change_rows' fold over any source of events: `changes` and `landings` are CHANGE and LANDED events, oldest first."""
    landed = {r: e["meta"]["sha"] for e in landings if e.get("arc") == arc for r in e["meta"].get("rows") or []}
    return [{"id": e["id"], "ts": e.get("ts"), "chair": e["meta"].get("chair"), "generation": e["meta"].get("generation"),
             "roles": list(e["meta"].get("roles") or []), "line": e["meta"]["line"], "key": e["meta"].get("key") or "",
             "files": list(e["meta"].get("files") or []), "sha": landed.get(e["id"], "")}
            for e in changes if e.get("arc") == arc]


def window_start(store, chair, generation):
    """Where the OC handoff's ledger-candidate window opens: {since, gen, basis}. The cursor of the manifest of the newest
    earlier generation whose handoff request the room logged `acked` ('acked handoff'); with none, the newest earlier
    generation's manifest ('earlier-generation manifest', not proof anyone accepted it); with none, the log's start."""
    for e in reversed(store.bucket(("event", "request_acked"))):
        m = e["meta"]
        got = _manifest_rec(store, chair, m.get("generation")) if m.get("kind") == "handoff" and _same(m.get("chair"), chair) \
            and isinstance(m.get("generation"), int) and generation is not None and m["generation"] < generation else None
        if got:
            return {"since": got[2], "gen": m["generation"], "basis": "acked handoff"}
    for _, gen, cursor in _manifests(store, chair):
        if isinstance(gen, int) and generation is not None and gen < generation:
            return {"since": cursor, "gen": gen, "basis": "earlier-generation manifest"}
    return {"since": 0, "gen": None, "basis": "log start"}


def _cleared(events, ruled, changes, items, view, since):
    """The board keys a ledger mutation (check, defer, amend, or an update whose result is not open) on an item that holds the key has dealt with since the
    key's newest window activity: its newest landing receipt or board move. Any such mutation counts; none has to cite the
    sha (orch 466533). An amend between a row's authoring and its landing is before the landing receipt, so it clears nothing.
    `ruled`: (rowid, meta) of every arc's phase_rule row after `since` up to the snapshot's cutoff, from the log: the Store
    keeps only the newest of them. Every key here moved after `since`, so an older ruling could clear none."""
    keyed = {c["id"]: c["key"] for c in changes if c["key"]}
    active = {}
    for e in events:
        if e.get("meta", {}).get("event") == LANDED and _rowid(e) > since:
            for r in e["meta"].get("rows") or []:
                if r in keyed:
                    active[keyed[r]] = max(active.get(keyed[r], 0), _rowid(e))
    for i in items:
        active[i["key"]] = max([active.get(i["key"], 0), *(int(x["id"][5:]) for x in i.get("events", []))])
    holders = {}
    for p in view["phases"]:
        for o in p["observations"]:
            for k in o["board_keys"]:
                holders.setdefault(k, set()).add(o["item_id"])
    rules = [(rowid, meta["payload"].get("item_id")) for rowid, meta in ruled
             if meta.get("op") in ("check", "defer", "amend")
             or (meta.get("op") == "update" and meta["payload"].get("state") != "open")]    # an update that leaves a row open deals with nothing
    return {k for k, at in active.items() if any(r > at and i in holders.get(k, ()) for r, i in rules)}


def phase_snapshot(store, arc, upto=None, rows=None, phase_service=None, window=None):
    """Sample the bound ledger and log at one cutoff; landing advisories select only joined rows. `window`
    (window_start's): only the landing receipts and board moves after window['since'], less what a later ledger mutation
    dealt with, so a handoff lists what is new rather than every landing ever; the result carries it."""
    source = {}
    try:
        if phase_service is None or phase_service.arc != arc:
            raise LedgerError("phase service is missing or belongs to another arc")
        events = [e for e in store.all_events() if _rowid(e) is not None]
        if upto is None:
            upto = max(map(_rowid, events), default=0)
        events = sorted((e for e in events if _rowid(e) <= upto), key=_rowid)
        since = window["since"] if window else -1
        landings = [e for e in events if e.get("meta", {}).get("event") == LANDED and _rowid(e) > since]
        changes = fold_change_rows([e for e in events if e.get("meta", {}).get("event") == CHANGE], landings, arc)
        items = [i for b in board.build_board(events)["boards"] if b["arc"] == arc for i in b["items"]]
        if window:      # the landings above are the window's already; an item stays only if it moved in it
            items = [i for i in items if any(int(x["id"][5:]) > since for x in i.get("events", []))]
        if rows is not None:
            changes = [c for c in changes if c["id"] in rows]
            keys = {c["key"] for c in changes if c["key"]}
            items = [i for i in items if i["key"] in keys]
        if not phase_service.db_enabled:
            return dict(phase_check.capture(phase_service.path, arc, items, changes), window=window)
        source = {"kind": "db", "cutoff": upto}
        view = phase_service.snapshot(upto, include_board_keys=True)
        source.update(version=view["version"], cursor=view["cursor"])
        if window:
            ruled = phase_service.log.lifecycle_between(("phase_rule",), since, upto + 1)
            done = _cleared(events, ruled, changes, items, view, since)
            changes = [c for c in changes if c["key"] not in done]
            items = [i for i in items if i["key"] not in done]
            # P37-12: a landing attested as awaiting its live proof drops out of the window, keyed on the EXACT landing event: a
            # row leaves only while that event is still its newest landing, so a later landing of the key, or a re-landing of
            # the same row (even at the same sha), is a new event and shows again. The row goes outright, so a key shared by
            # two items drops for both.
            newest = {r: e["id"] for e in events if e.get("meta", {}).get("event") == LANDED for r in e["meta"].get("rows") or []}
            awaited = {r for e in events if e.get("meta", {}).get("event") == AWAITING
                       for r in e["meta"].get("rows") or [] if newest.get(r) == e["meta"]["landing"]}
            changes = [c for c in changes if c["id"] not in awaited]
        return dict(phase_check.project(view, arc, items, changes, db_keys=True),
                    sha256=None, error=None, source=source, window=window)
    except Exception as e:                     # noqa: BLE001 — advisory failures must never stop a handoff or landing
        return {"entries": [], "file_only": [], "sha256": None, "source": source,
                "error": f"{type(e).__name__}: {e}"}


def _page_text(store, shown, bare):
    """Text and refs for the note rows among `shown`, by one read; `bare`: note id -> its row without them."""
    notes = [r for r in shown if r["kind"] == "note"]
    for r, n in zip(notes, _fill(store, [bare[r["id"]] for r in notes])):
        r.update(text=n["ruling"] + (f" — {n['why']}" if n["why"] else ""), refs=n["refs"])


def rows_view(store, arc, chair=None, role=None, kind="all", history=False, limit=20):
    """One arc's rows, newest first: notes and change rows, for one chair or a role's cohort across chairs and
    generations (by the roles each row recorded; a legacy row records none). Never crosses arcs. A retired or
    superseded row and a tombstone show only with `history`, marked. Every kind reads the arc's note fold, not the whole-log
    projection (orch#154: the Steward brief's notes section grew with every hot event; with no `upto` or `own` the
    projection's notes ARE this fold).
    A note's text is read after the cut, for the rows shown."""
    notes = _arc_notes(store, arc)
    retired = {i: n["id"] for n in notes for i in n["supersedes"]}
    out, bare = [], {}
    for n in notes if kind in ("all", "note") else []:
        if n["none"] or (not history and (n["retire"] or n["id"] in retired)):
            continue
        bare[n["id"]] = n
        out.append({"id": n["id"], "kind": "note", "chair": n["chair"], "generation": n["generation"],
                    "roles": n["roles"],
                    **({"retired_by": retired[n["id"]]} if n["id"] in retired else {}),
                    **({"tombstone": True} if n["retire"] else {})})
    for r in change_rows(store, arc) if kind in ("all", "change") else []:
        out.append({"id": r["id"], "kind": "change", "chair": r["chair"], "generation": r["generation"],
                    "roles": r["roles"], "text": r["line"], "key": r["key"], "files": r["files"], "sha": r["sha"]})
    out = [r for r in out if (chair is None or r["chair"] == chair)
           and (role is None or roles.role_key(role) in map(roles.role_key, r["roles"]))]
    out.sort(key=lambda r: -int(r["id"][5:]))
    limit = max(1, min(limit, ROWS_MAX))
    shown = out[:limit]
    _page_text(store, shown, bare)
    cut = [dict(r, text=r["text"] if len(r["text"]) <= 600 else r["text"][:599] + "…") for r in shown]
    return {"arc": arc, "rows": cut, "more": max(0, len(out) - limit)}


def _manifest_rec(store, chair, generation=None):
    """The chair's latest manifest's (id, generation, cursor) (that generation's when given), or None."""
    return next((r for r in _manifests(store, chair) if generation is None or r[1] == generation), None)


def manifest_of(store, chair, generation=None):
    """The chair's latest handoff manifest event (that generation's when given), or None. An old one is read back from SQLite."""
    rec = _manifest_rec(store, chair, generation)
    return store.get(rec[0]) if rec else None


def handoff_bound(store, chair, generation):
    """project()'s upto/relay for this chair's generation, from its manifest: the cursor and the relay events it saw.
    {} with no manifest (the projection is then as of now)."""
    e = manifest_of(store, chair, generation)
    return {"upto": e["meta"]["cursor"], "relay": set(e["meta"].get("relay") or [])} if e else {}


def prev_cursor(store, chair, generation):
    """The high-water rowid of this chair's previous handoff (its newest manifest of an earlier generation), 0 with none:
    the drift review checks only the rows after it."""
    for _, gen, cursor in _manifests(store, chair):
        if isinstance(gen, int) and generation is not None and gen < generation:
            return cursor
    return 0


def file_manifest(log, store, arc, chair, generation, roles, next_, phase_service=None):
    """ONE immutable manifest per (chair, generation), recorded at its first handoff call and reused after: the high-water
    rowid, the rows the document selects and the next steps. The document and the drift review both read the projection
    as of that cursor, so a retry or a review minutes later sees the same rows."""
    got = manifest_of(store, chair, generation)
    if got is not None:
        return got
    p = project(store, arc)
    gone = {i for n in p["notes"] for i in n["supersedes"]}
    rows = [n["id"] for n in p["notes"] if n["chair"] == chair and n["generation"] == generation
            and n["id"] not in gone and not n["retire"]]
    # the relay events the projection can read (the owner's words), by id: the receipt boundary a relay file's own ts can't be
    seen = [e["id"] for e in store.all_events() if _rowid(e) is None and e.get("arc") == arc and e.get("from") == "jake"
            and e.get("kind") != "system"][-RELAY_SEEN:]
    phase = {"phase_check": phase_snapshot(store, arc, upto=p["cursor"], phase_service=phase_service,
                                           window=window_start(store, chair, generation))} \
        if is_owner(roles) else {}
    return db.record(log, store, frm="room", to=["room"], kind="system", arc=arc,
                     body=f"handoff manifest {chair} g{generation}: cursor room:{p['cursor']}, {len(rows)} rows",
                     meta={"event": MANIFEST, "chair": chair, "generation": generation, "roles": list(roles),
                           "cursor": p["cursor"], "rows": rows, "relay": seen, "next": next_, **phase})


# ---- the seam --------------------------------------------------------------------------------------------------------
def _path(ws, name):
    return canon.shown(os.path.join(str(ws), "_scratch", "handoff", name))


def _write(ws, name, text):
    path = _path(ws, name)
    canon.write_atomic(path, text.encode("utf-8"))
    return path


def noted(store, chair, generation):
    """Whether this chair's generation recorded a note (a ruling or none: true)."""
    return bool(_chair_notes(store, chair, generation))


def handoff_doc(log, store, arc, chair, generation, next_, ws, oc=False, drift=None):
    """Render the chair's handoff document into its own _scratch/handoff/, where requests._owned takes it. -> {doc,
    changelog}: an OC's handoff also gets its PROPOSED changelog digest beside it (note 73581), else None. A non-OC
    generation that left no note is flagged at the top and told once, loudly (oc room:41345); an OC's is refused before
    it gets here (mcp._handoff). A failure raises, and the handoff tool refuses by name. `drift`: render's."""
    p = project(store, arc, own=(chair, generation), **handoff_bound(store, chair, generation))   # as of the manifest, not now
    if oc:
        manifest = manifest_of(store, chair, generation)
        p["phase_manifest"] = manifest["id"] if manifest else "unavailable"
        p["phase_check"] = (manifest["meta"].get("phase_check") if manifest else None) or {
            "error": "this manifest has no phase snapshot", "sha256": None}
    mine = any(n["chair"] == chair and n["generation"] == generation for n in p["notes"])   # the flag reads the same p
    cl_name = f"{chair}_g{generation}_changelog.md"
    text = render(p, chair, generation, next_, flag=not mine, changelog=_path(ws, cl_name) if oc else None, drift=drift)
    log_path = _write(ws, cl_name, digest(p, chair, generation)) if oc else None
    path = _write(ws, f"{chair}_g{generation}_room.md", text)
    if not mine:
        db.record(log, store, frm="room", to=[chair], kind="say", arc=arc,
                  body=f"{chair} g{generation} is handing off with no note this generation. Its rendered document "
                       f"({path}) says so at the top. Record one now if a ruling is missing: room.note.",
                  meta={"event": "note_missing", "chair": chair, "generation": generation, "doc": path})
    return {"doc": path, "changelog": log_path}


def snapshot(store, arc, chair, generation, ws, n):
    """The projection rendered at an OC compaction (cxc2 room:41233). The caller turns a failure into one warning."""
    return _write(ws, f"{chair}_g{generation}_compact{n}.md", render(
        project(store, arc, own=(chair, generation)), chair, generation, f"(a snapshot at compaction {n}; {chair} is still working)"))
