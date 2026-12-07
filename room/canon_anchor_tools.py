"""The product canon server's session tools, second half (orch#53, P21-35 S2b2): `anchor` and `anchor_set`.

The target is the legacy librarian's OUTPUT (tests/test_canon_anchor.py runs both on one fixture tree); the code is not its code. What differs,
by design, from the legacy librarian (each a named divergence, plan s2b_plan.md section 2):
  · the session is the verified one the /mcp gate put in canon_sessions.CURRENT. There is no unknown-sid path (the legacy librarian's "any
    placeholder returns the full floor") and no group-name-as-sid note: the gate refuses both before a tool runs;
  · an anchor change is computed on a copy of the session record and committed with the save, so a failed save fails the call
    loudly and marks nothing as served (the legacy librarian marks first and swallows the failed write);
  · a missing part >= 2 of an anchor cannot be re-sliced, and part 1 already marked every body served. So the miss clears the
    session's served-document record (`seen`) first, which makes the next anchor re-send everything, and the error says so.
"""
import difflib
from datetime import datetime, timezone
from pathlib import Path

from . import canon_sessions
from .canon_serve import _banner, _deliver, _group, _log, _max_part_chars, _norm, _read, _sections, _stamp
from .canon_session_tools import (STORE, _anchor_floor, _parse_entry, _parts, _remember, _resend_every, _section_hash,
                                  _should_section)


def _entry_banner(entry):
    """_banner for a floor/set entry ('group/rel[#sec]'); '' on anything unresolvable."""
    try:
        group, rel, _sec = _parse_entry(entry)
        g = _group(group)
        return _banner(Path(g["root"]) / rel) if g else ""
    except Exception:
        return ""


def _serve_entry(entry):
    """(label, body, hash) for one floor/set entry, or (label, error_text, None)."""
    group, rel, sec = _parse_entry(entry)
    label = f"{group}/{rel}" + (f"#{sec}" if sec else "")
    if sec and not _should_section(rel):
        return label, f"ERROR: '{entry}' names a section on a non-markdown file. Non-markdown is never sectioned.", None
    body = _read(group, rel)
    if body.startswith("ERROR:"):
        return label, body, None
    if sec:
        hits = [b for k, h, _d, b in _sections(body) if k.lower() == sec.lower() or _norm(h) == _norm(sec)]
        if not hits:
            return label, f"ERROR: section '{sec}' not found in {group}/{rel}.", None
        body = hits[0]
    return label, body, _section_hash(body)


def _near_misses(want, keys, headings, limit=5):
    w = want.strip().lower()
    pref = [k for k in keys if k.lower().startswith(w) or w.startswith(k.lower())]
    rest = sorted((k for k in keys if k not in pref), key=lambda k: difflib.SequenceMatcher(None, w, k.lower()).ratio(), reverse=True)
    return [f"{k}  ({headings.get(k, '')[:60]})" for k in (pref + rest)[:limit]]


def _normalise_docs(docs):
    """A declared set as a list OR a newline-separated string -> [entry, ...]; None if it is neither."""
    if isinstance(docs, str):
        parts = docs.replace("\r\n", "\n").split("\n")
    elif isinstance(docs, (list, tuple)):
        parts = [p for d in docs for p in str(d).replace("\r\n", "\n").split("\n")]
    else:
        return None
    return [p.strip() for p in parts if p.strip()]


def _resolve_set_entry(entry):
    """(detail, None) on success, (None, error_string) on failure. NEVER partial."""
    try:
        group, rel, sec = _parse_entry(entry)
    except ValueError as e:
        return None, f"'{entry}' -> {e}"
    if _group(group) is None:
        return None, f"'{entry}' -> unknown group '{group}'. Use allow() to see groups."
    text = _read(group, rel)
    if text.startswith("ERROR:"):
        return None, f"'{entry}' -> {text}"
    label, heading, body = f"{group}/{rel}", "", text
    if sec:
        if not _should_section(rel):
            return None, (f"'{entry}' -> '#{sec}' requests a section of a NON-MARKDOWN file. "
                          f"Only markdown is sectioned; drop the #section to take it whole.")
        secs = _sections(text)
        hits = [(k, h, b) for k, h, _d, b in secs if k.lower() == sec.lower() or _norm(h) == _norm(sec)]
        if not hits:
            keys, headings = [k for k, _h, _d, _b in secs], {k: h for k, h, _d, _b in secs}
            return None, (f"'{entry}' -> no section '{sec}' in {group}/{rel} ({len(keys)} sections exist). "
                          f"Did you mean: " + " · ".join(_near_misses(sec, keys, headings, 3)))
        k, heading, body = hits[0]
        label = f"{group}/{rel}#{k}"
    return {"entry": entry, "label": label, "heading": heading, "chars": len(body), "hash": _section_hash(body)}, None


def _payload_line(text):
    """Chars are EXACT; tokens are chars/4 and an ESTIMATE."""
    c = len(text)
    return f"[payload: {c:,} chars · ~{c // 4:,} tokens ESTIMATE (chars/4, not a count)]"


def _iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _both_names(tool, sid, session_id, nothing):
    return (f"ERROR: {tool}() received BOTH of its {'argument' if tool == 'anchor' else 'id argument'} names with DIFFERENT values.\n"
            f"  sid        = '{sid}'\n  session_id = '{session_id}'\n"
            f"They are aliases for one argument and cannot disagree. {nothing} Re-call with exactly one of them.")


def _anchor_body(rec, verified, floor):
    """Run one anchor against a COPY of the session's record: -> the payload text. Mutates `rec` (anchors, seen, set_change)."""
    rec["anchors"] += 1
    out = ["===== RE-ANCHOR =====",
           f"session {verified} · anchor #{rec['anchors']} · booted {rec.get('project') or '(no project)'} at {_iso(rec['created'])}"]
    declared = rec.get("set")
    if not declared:
        out.append(
            "\n** NO ANCHOR SET DECLARED — serving FLOOR ONLY. **\n"
            "   Declare one with anchor_set(sid=..., docs=..., turn=N) — the ignition prompt\n"
            "   carries it under 'ANCHOR SET:'.\n"
            "   The floor is never empty and is RE-READ on every anchor regardless — its\n"
            "   body is re-sent when it changed, when you have never read it, or every Nth\n"
            "   anchor. This is a complete anchor, not a degraded one.")
    if sc := rec.pop("set_change", None):
        out.append(f"\n** SET CHANGED at turn {sc['turn']}: {', '.join(sc['old']) or '(none)'} -> {', '.join(sc['new']) or '(none)'} **\n"
                   f"   This is evidence, not an error. A set amended repeatedly is a "
                   f"destination that moved — say so in the report.")
    n, now_i, seen = _resend_every(), rec["anchors"], rec["seen"]
    status, bodies, errors = [], [], []
    for entry in [*floor, *(declared or [])]:
        try:
            label, body, h = _serve_entry(entry)
        except ValueError as e:
            errors.append(f"{entry}: {e}")
            continue
        if h is None:
            errors.append(f"{label}: {body}")
            continue
        old = seen.get(label)
        prior, last = (old.get("hash"), old.get("served_at")) if isinstance(old, dict) else (None, None)
        if prior is not None and prior != h:
            note = f"RE-SENT — changed since your last read [{prior} -> {h}]"
        elif last is None:
            note = "RE-SENT — first time this session"
        elif now_i - last >= n:
            note = f"RE-SENT — {now_i - last} anchors since you last read it (unchanged)"
        else:
            note = None
        status.append((label, h, note))
        if note is not None:
            bodies.append(f"\n----- {label} -----  [{note}]\n{_entry_banner(entry)}{body}")
        seen[label] = {"hash": h, "served_at": now_i if note is not None else last}
    width = min(max((len(label) for label, _h, _n in status), default=24), 64)
    out.append(f"\n===== DOCUMENT STATUS — {len(status)} documents · {len(bodies)} re-sent · "
               f"{len(status) - len(bodies)} withheld · resend_every_n_anchors={n} =====")
    for label, h, note in status:
        if note:
            out.append(f"  {label:<{width}}  [hash {h}] {note} -> body below")
        else:
            out.append(f"  {label:<{width}}  [hash {h}] CURRENT IN YOUR CONTEXT — RE-READ YOUR COPY IN FULL.")
            out.append(f"  {'':<{width}}             Not sent to save context. Not permission to skip it.")
    if errors:
        out.append("\n!! ENTRIES THAT DID NOT RESOLVE — this anchor is incomplete:")
        out.extend(f"  {e}" for e in errors)
    out.append("\n===== BODIES =====")
    out.extend(bodies or ["(nothing re-sent this anchor — every document is "
                          "already current in your context, and every one of them still has to be "
                          "re-read from that copy.)"])
    out.append("\n===== NOW REPORT — before any other response =====")
    out.append(
        "ONE LINE PER DOCUMENT BELOW — every one of them, re-sent and withheld alike.\n"
        "THE WITHHELD ONES ARE THE ONES AT RISK: you are reporting against a copy already in\n"
        "your context, and a stale copy re-reads its own INDEX — headings, ordering, numbers\n"
        "you already quoted — and produces confident, well-formed, INCOMPLETE output. That is\n"
        "the failure this design exists to catch, and it does not look like a failure.")
    for label, _h, note in status:
        out.append(f"  {label} — ALIGNED | DRIFT: <what diverged, with the receipt>" + ("" if note else "   [WITHHELD — re-read your own copy]"))
    out.append(
        "Then: at least one finding with its counter-argument; dest (held/moved and on whose\n"
        "word); state, TAGGED [verified-by-me | claimed-by-another-agent | inferred]; next.\n"
        "A clean bill on every line is the same tell as a review panel that clears everything —\n"
        "if nothing drifted, say what you checked and what nearly went wrong.")
    return "\n".join(out)


def anchor(sid: str = "", session_id: str = "", part: int = 1) -> str:
    """RE-ANCHOR a session — a DRIFT CHECK, not a retrieval. Serves the floor (always)
    plus any section that has CHANGED since this session last read it, and nothing else.
    Calling this obligates you to RE-READ what comes back and report alignment/drift per
    section — the reading and the report are the point; the payload is deliberately small
    so there is no cost argument for skipping either.

    TWO NAMES FOR ONE ARGUMENT: `sid` and `session_id` are ALIASES and mean exactly the same
    thing. Pass EITHER, not both; the session is the one this connection initialized, so
    either may be omitted, and a value that names another session is refused."""
    _stamp("anchor")
    if sid and session_id and sid != session_id:
        return _both_names("anchor", sid, session_id, "This call did NOT anchor anything.")
    verified = canon_sessions.CURRENT.get()
    if verified is None:
        return "ERROR: anchor needs a verified session: initialize, then send Mcp-Session-Id with its credential."
    try:
        part = int(part)
    except (TypeError, ValueError):
        return f"ERROR: part must be an integer (got {part!r})."
    args = f"'{verified}'"
    if part == 1:
        _parts.pop((verified, "anchor"), None)    # a new part 1 retires the old cache (P37-6 R35)
    if part != 1:
        cached = _parts.get((verified, "anchor"))
        if cached is not None:
            return _deliver(cached, "anchor", args, part)
        STORE[0].update(verified, lambda rec: rec.update(seen={}))
        return (f"ERROR: no part-1 delivery on record for sid '{verified}' (anchor) — part 1 was never served on this sid, "
                f"its result fit in one part, or the switchboard restarted since. Part 1 already counted every body as "
                f"served, so this session's served-document record has been RESET: your next anchor({args}) re-sends "
                f"every document in full. Call anchor({args}).")
    floor = _anchor_floor()
    payload = STORE[0].update(verified, lambda rec: _anchor_body(rec, verified, floor))
    full = payload + "\n" + _payload_line(payload)
    if len(full) > _max_part_chars():
        _remember(verified, "anchor", full)
    return _deliver(full, "anchor", args, 1)


def anchor_set(sid: str = "", docs: str | list = "", turn: int = -1, session_id: str = "") -> str:
    """DECLARE this session's anchor set — the docs anchor() re-serves alongside the floor.
    Call once at ignition, transcribing the 'ANCHOR SET:' block from your ignition prompt.

    sid          your session id; `session_id` is an ALIAS for it — pass either, not both. Either
                 may be omitted (the session is the one this connection initialized).
    docs         the entries, as a LIST or as a NEWLINE-SEPARATED STRING. Both work.
                 Each entry is 'group/path' or 'group/path#section', e.g.
                 'sample/canon/Guide.md#3'. SECTIONS ARE THE DEFAULT — a whole-document entry
                 is legal but costs the whole document on every anchor that serves it.
    turn         the current turn number. Required — the librarian cannot know it, and every
                 set change is logged with it.

    ALL OR NOTHING: if any entry fails to resolve — path not on disk, unknown group, section
    matching no heading — NOTHING is registered and any set already registered is untouched.
    The resolved set is echoed back in full so a transcription error is visible at turn 1
    rather than at the first anchor. Calling again REPLACES the set and the next anchor
    announces it."""
    _stamp("anchor_set")
    if sid and session_id and sid != session_id:
        return _both_names("anchor_set", sid, session_id, "NOTHING was registered.")
    verified = canon_sessions.CURRENT.get()
    if verified is None:
        return "ERROR: anchor_set needs a verified session: initialize, then send Mcp-Session-Id with its credential."
    try:
        turn_i = int(turn)
    except (TypeError, ValueError):
        turn_i = -1
    if turn_i < 0:
        return ("ERROR: anchor_set() requires `turn` — the current turn number of your "
                "session.\nThe librarian cannot know it, and every set change is logged with "
                "it so an amended set can be read as a destination that moved.\n"
                "Re-call as anchor_set(sid='...', docs=..., turn=N). NOTHING was registered.")
    items = _normalise_docs(docs)
    if items is None:
        return (f"ERROR: anchor_set() could not read `docs` (got {type(docs).__name__}). "
                f"Pass a LIST of entries, or a single NEWLINE-SEPARATED STRING. "
                f"NOTHING was registered.")
    if not items:
        return ("ERROR: anchor_set() received an EMPTY set. To anchor on the floor alone, "
                "simply do not declare a set — anchor() serves the floor unconditionally and "
                "says NO ANCHOR SET DECLARED. NOTHING was registered.")
    details, errors = [], []
    for e in items:
        d, err = _resolve_set_entry(e)
        (errors if err else details).append(err or d)
    existing = list((STORE[0].get(verified) or {}).get("set") or [])
    if errors:
        return "\n".join([f"ERROR: anchor_set() resolved {len(details)} of {len(items)} entries. NOTHING WAS REGISTERED.", "", "Failed:",
                          *[f"  · {e}" for e in errors], "",
                          "The set already registered for this session is UNCHANGED: "
                          + (", ".join(existing) if existing else "(none was registered)"),
                          "Fix the failing entries and re-call with the COMPLETE set — this call "
                          "replaces, it does not append."])
    new = [d["label"] for d in details]

    def register(rec):
        if rec.get("set") and rec["set"] != new:
            rec["set_change"] = {"turn": turn_i, "old": list(rec["set"]), "new": new}
        rec.update(set=new, set_turn=turn_i)

    STORE[0].update(verified, register)
    _log(f"anchor_set: {verified} turn {turn_i} — {len(new)} entries: {', '.join(new)}"
         + (f"  (REPLACED: {', '.join(existing)})" if existing else ""))
    out = ["===== ANCHOR SET REGISTERED =====", f"session {verified} · turn {turn_i} · {len(new)} entries"]
    if existing and existing != new:
        out.append(f"\n** REPLACES the previous set ({len(existing)} entries). The next "
                   f"anchor will announce SET CHANGED at turn {turn_i}. **")
    out.append("")
    for i, d in enumerate(details, 1):
        out.append(f"  {i}. {d['entry']}")
        out.append(f"       -> {d['label']}" + (f"   heading: {d['heading']}" if d["heading"] else "   (whole document)")
                   + f"   {d['chars']:,} chars · hash {d['hash']}")
    out.append("\nRead this list against the 'ANCHOR SET:' block in your ignition prompt, line "
               "for line.\nA transcription error is visible HERE, at turn 1 — not at the first "
               "anchor.\nThe floor is served on every anchor regardless and is never listed "
               "here.")
    return "\n".join(out)
