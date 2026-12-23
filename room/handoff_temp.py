"""P23-269 S3b (original b2): what a non-OC handoff says about the chair's own temp, and the duty it cannot leave behind.

    places(chairs, chair, generation, session)   the places the room can locate without trusting the chair: this generation's root and
                                                 the authenticated session's scratchpad, each measured by lstat only, no link followed
    settle(...)                                  once per (chair, generation), BEFORE the manifest: a place over FLOOR, or one the room
                                                 cannot measure, refuses the handoff until the chair records its exact path and a
                                                 disposition; then the measurement is recorded and one board row per released path ensured

The room never deletes here and never asks the chair to: a chair has no delete authority, so "clean it first" would deadlock it. A released
path becomes a board row (a temp_path obligation), which board.temp_rules then holds closed until the path is absent or the OC holds a blocker.
"""
import os
import re
import stat
import tempfile

from . import board, chair_tmp, db, fence, ledger, rules

FLOOR = 100 * 1024 * 1024              # orch 1422457
RELEASE = re.compile(r"\b(?:left for (?:OC|Desk|the owner)|blocker)\b", re.I)


class Held(ValueError):
    """A handoff the room refuses, by name: a place it will not let a chair walk away from unrecorded."""


def _step(path):
    """'plain' (a directory, no link), 'link', 'unreadable', or 'absent' (nothing there, or not a directory)."""
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return "absent"
    except OSError:
        return "unreadable"
    if fence.is_link(st):
        return "link"
    return "plain" if stat.S_ISDIR(st.st_mode) else "absent"


def _walk(seg, session):
    """One segment folder: ('pad', its scratchpad), ('suspect', (path, why)) for a link or unreadable folder on the way, or None."""
    way = (seg, os.path.join(seg, session), os.path.join(seg, session, "scratchpad"))
    for path in way:
        step = _step(path)
        if step == "absent":
            return None
        if step != "plain":
            return "suspect", (path, step)
    return "pad", way[-1]


def _pads(session, bases):
    """-> (pads, suspect): the session's scratchpads <base>\\claude\\<segment>\\<session>\\scratchpad, found WITHOUT following a link (rules._own_pad
    follows them). The base itself is checked first (lstat follows a link in any ancestor), then claude\\, then each segment: a link, junction
    or unreadable folder anywhere on the way is a suspect (path, why), never descended into and never read as clean."""
    pads, suspect = [], []
    if not isinstance(session, str) or not rules.SESSION_ID.fullmatch(session):
        return pads, suspect
    for base in bases:
        claude = os.path.join(base, "claude")
        step, at = next(((s, p) for p in (base, claude) if (s := _step(p)) != "plain"), ("plain", claude))
        if step != "plain":
            if step != "absent":
                suspect.append((at, step))
            continue
        try:
            with os.scandir(claude) as it:
                segments = [e.path for e in it]
        except OSError:
            suspect.append((claude, "unreadable"))
            continue
        for got in filter(None, (_walk(seg, session) for seg in segments)):
            (pads if got[0] == "pad" else suspect).append(got[1])
    return pads, suspect


def _inside(path, root):
    path, root = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(root))
    return path == root or path.startswith(root + os.sep)


def _place(kind, path, measured):
    return {"kind": kind, "path": str(path), **measured}


def places(chairs, chair, generation, session):
    """-> (places, pad): {kind, path, bytes, files, newest, links, unreadable} for what was found, and `pad` in found | none | several (a
    scratchpad the room cannot pick is unknown, never proof of clean). A pad inside the root is the root's, not measured twice."""
    try:
        root = chair_tmp.root_of(chairs, chair, generation)
    except chair_tmp.TmpError:
        return [], "none"
    out = []
    if os.path.lexists(root):
        out.append(_place("root", root, chair_tmp.measure(root)))
    first = rules.SCRATCH_BASE or tempfile.gettempdir()
    bases = [first]
    # the root's own tmp\ is a base only when the root's whole chain is plain: a link in it is already reported by measure, and never descended
    if os.path.normcase(str(root / "tmp")) != os.path.normcase(first) and all(_step(part) == "plain" for part in (root, *root.parents[:4])):
        bases.append(str(root / "tmp"))
    pads, suspect = _pads(session, bases)
    gone = {"link": {"links": 1, "unreadable": 0}, "unreadable": {"links": 0, "unreadable": 1}}
    out += [_place("pad", path, {"bytes": 0, "files": 0, "newest": 0.0, **gone[why]}) for path, why in suspect]
    pad = "found" if len(pads) == 1 else "several" if pads else "none"
    if len(pads) == 1 and not _inside(pads[0], root):
        out.append(_place("pad", pads[0], chair_tmp.measure(pads[0], chain=False)))
    return out, pad


def held(place):
    return place["bytes"] > FLOOR or bool(place["links"] or place["unreadable"])


def _spell(text):
    return text.replace("\\", "/").lower()


_TOKEN_REST = re.compile(r"""[^\s"'`)\]}>]*""")


def _names(path, text):
    """Whether `text` writes `path` as a whole token: the token runs from the path to whitespace, a closing quote or bracket, or the end;
    one trailing sentence mark and one trailing slash are stripped; what is left, spelled as the path is, must EQUAL it. A longer name
    (g10 vs g100, g1.bak), a child (<path>/tmp, //x) and a traversal (/../x) are other tokens."""
    want, spelled = _spell(path), _spell(text)
    for hit in re.finditer(r"(?<![\w/])" + re.escape(want), spelled):
        token = want + _TOKEN_REST.match(spelled, hit.end()).group(0)
        token = token[:-1] if token[-1] in ".,;:!?" else token
        if (token[:-1] if token.endswith("/") else token) == want:
            return True
    return False


def released(path, texts):
    """-> the disposition word (`left for oc`, `left for desk`, `left for the owner` or `blocker`) of the first text that carries one and
    names the exact `path` as a whole token (_names), else None."""
    for text in texts:
        said = RELEASE.search(text)
        if said and _names(path, text):
            return said.group(0).lower()
    return None


def _refusal(due):
    names = "; ".join(chair_tmp.describe(p) for p in due)
    return (f"your temp holds more than {chair_tmp.size_text(FLOOR)} or something the room cannot measure: {names}. The room does not ask you to clean it. "
            "Put its exact path and 'left for OC', 'left for Desk', 'left for the owner' or 'blocker' in your next, or in a note this "
            "generation (a doc= handoff takes it from a note), then hand off again")


def settle(log, store, arc, chair, generation, session, chairs, texts, owner, lock):
    """The b2 step of one non-OC handoff. -> the recorded temp_block event. `texts`: this call's next and this generation's notes. An
    existing event for (chair, generation) is REUSED, never re-measured (a retry, or a crash after it was written); its released paths'
    board rows are ensured every time, including one whose row was since closed, so a crash between the event and a row loses no duty."""
    ev = ledger.temp_block_of(store, chair, generation)
    if ev is None:
        found, pad = places(chairs, chair, generation, session)
        due = [p for p in found if held(p)]
        said = {p["path"]: released(p["path"], texts) for p in due}
        if not all(said.values()):
            raise Held(_refusal([p for p in due if not said[p["path"]]]))
        ev = db.record(log, store, frm="room", to=["room"], kind="system", arc=arc,
                       body=f"temp block {chair} g{generation}: {len(found)} place(s), {len(due)} released",
                       meta={"event": ledger.TEMP_EVENT, "chair": chair, "generation": generation, "places": found, "pad": pad,
                             "released": said})
    _ensure_rows(log, store, arc, chair, generation, ev, owner, lock)
    return ev


def _ensure_rows(log, store, arc, chair, generation, ev, owner, lock):
    meta = ev["meta"]
    have = {it.get("temp_path") for b in board.build_board(board.events(store))["boards"] if b["arc"] == arc for it in b["items"]}
    for p in (p for p in meta["places"] if p["path"] in meta["released"] and p["path"] not in have):
        item = {"lede": f"temp {p['path']}", "temp_path": p["path"],
                "summary": f"{chair_tmp.describe(p)} · released: {meta['released'][p['path']]}"}
        with lock:         # the count and the append are one step (mcp._BOARD_ADD, P37-3 F5)
            board.record(log, store, chair, arc, "add", board.next_key(store, chair), item, owner=owner, generation=generation)
