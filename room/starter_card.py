"""P46-10: the starter anchor card a new room is offered, built from its foundation files in the format anchor.py serves.

A non-tsar card lives at <canon>/anchors/<arc>/Anchor_Card.md, beside the foundation folder. anchor.py serves it only when its `review:`
line starts "PASS " and every source hash is current; otherwise every doc is served whole and the card is not read. So the starter
says "starter, unreviewed" and changes nothing at an anchor until the OC edits it, revw reviews it and the OC records the PASS line.

    build(project, foundation, universal_root, now=None)       -> the card text
    write(path, text)                                          -> "written" | "kept" (an existing card is never overwritten)
    classify(card, current)                                    -> absent | starter | pending | stale | reviewed
    read_state(path, foundation, universal_root)               -> {state, review, listed, current, stale, uncovered}

Nothing here edits a foundation file or a card that exists.
"""
import contextlib
import os
import re
from datetime import datetime, timezone

from . import canon

CARD_NAME = "Anchor_Card.md"
STARTER_REVIEW = "starter, unreviewed"
HEADINGS_MAX, PARA_CAP = 12, 240
FENCE = "```"


def card_path(foundation, arc):
    """Where anchor.py looks for this arc's card: the folder beside `foundation`, one per arc."""
    return os.path.join(os.path.dirname(foundation), "anchors", arc, CARD_NAME)


def _foundation_names(foundation):
    return canon._mds(foundation, "foundation")          # the boot's own listing: top-level .md files, so the sources match the READs


def sources(foundation, universal_root):
    """-> ({source name: sha256}, [foundation names the card cannot list]). Names are what anchor.py compares: the universal
    docs, then each foundation file by its name under the foundation. A name SOURCE_LINE cannot parse is left out, so it is served whole."""
    found, unlisted = {}, []
    for root, name in [(universal_root, n) for n in canon.universal_docs()] + [(foundation, n) for n in _foundation_names(foundation)]:
        if not canon.SOURCE_LINE.fullmatch(f"  {name}: {'0' * 64}"):
            unlisted.append(name)
            continue
        found[name] = canon.read_doc(os.path.join(root, name))["sha256"]
    return found, unlisted


def _digest(text):
    """(description, [(heading, first paragraph)]) of one foundation file: its frontmatter description and each `## ` heading with the
    start of the paragraph under it. A heading inside a code fence is not one. Mechanical on purpose: the OC rewrites it."""
    text = text.replace("\r\n", "\n")
    desc = ""
    if text.startswith("---\n") and "\n---\n" in text[3:]:
        head, _, text = text[4:].partition("\n---\n")
        desc = next((line.partition(":")[2].strip() for line in head.splitlines() if line.startswith("description:")), "")
    out, lines, fenced = [], text.splitlines(), False
    for i, line in enumerate(lines):
        if line.startswith(FENCE):
            fenced = not fenced
        if fenced or not line.startswith("## "):
            continue
        para = []
        for nxt in lines[i + 1:]:
            if nxt.startswith(("## ", "# ", FENCE, "|", ">", "---")) or (para and not nxt.strip()):
                break
            if nxt.strip():
                para.append(nxt.strip())
        out.append((line[3:].strip(), re.sub(r"\s+", " ", " ".join(para))[:PARA_CAP]))
    return desc, out


def _section(root, group, name):
    """One file's section: `group` is the source folder's name on the card, `universal` or `foundation`."""
    desc, heads = _digest(canon.read_doc(os.path.join(root, name))["text"])
    lines = [f"## `{name}` (source: `{group}/{name}`)", "", f"**Description:** {desc or '(none)'}", ""]
    lines += [f"· **{head}.** {para or '(no text)'}" for head, para in heads[:HEADINGS_MAX]]
    if len(heads) > HEADINGS_MAX:
        lines.append(f"· ...and {len(heads) - HEADINGS_MAX} more headings; read the source.")
    lines += ["", "**FILL IN:** the operative rules of this file, in the OC's words. Anything this section omits is not carried at an anchor.", ""]
    return "\n".join(lines)


def build(project, foundation, universal_root, now=None):
    """The starter card's text. Raises canon.CanonError when a source cannot be read (named by canon.read_doc)."""
    listed, unlisted = sources(foundation, universal_root)
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    head = (f"---\ntype: card\ndescription: {project} OC anchor card (starter): the universal docs plus the foundation files, served between full reads\n"
            f"revision: 1\nreview: {STARTER_REVIEW}\nsources:\n" + "".join(f"  {name}: {sha}\n" for name, sha in listed.items())
            + f"generated: {{ by: process:starter_card, at: {stamp} }}\n---\n")
    intro = (f"# {project} OC anchor card (starter)\n\n"
             "**This card is not the canon, and it is a STARTER: the room generated it from the files above and nobody has read it.** "
             "Until its `review:` line starts `PASS `, an anchor ignores it and serves every file whole. To put it to work: the OC "
             "rewrites each FILL IN section so it carries the file's operative rules, revw reviews it, and the OC sets `review:` to "
             "`PASS revw room:<id>`. A source whose hash differs from the one above is served whole, so refresh a hash after you "
             "edit its file, and the card needs a new review.\n"
             + (f"\n**Not listed, served whole:** {', '.join(unlisted)} (a name the card cannot hash).\n" if unlisted else "")
             + "\n---\n\n")
    universal = "\n".join(_section(universal_root, "universal", n) for n in canon.universal_docs() if n not in unlisted)
    return head + intro + universal + "\n---\n\n" + "\n".join(_section(foundation, "foundation", n) for n in _foundation_names(foundation)
                                                           if n not in unlisted) + "\n"


def write(path, text):
    """-> "written", or "kept" when a card is already there (a reviewed card is never replaced). The text lands whole or not at all:
    it is written beside the card, then linked into place, which refuses an existing name."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.link(tmp, path)
    except FileExistsError:
        return "kept"
    finally:
        with contextlib.suppress(OSError):           # the temp only: a card in place is never touched, and the first failure is the one raised
            os.remove(tmp)
    return "written"


def classify(card, current):
    """The card's state against the docs an anchor would serve. `card` is canon.card_doc's dict or None; `current` is {name: sha256}.
    reviewed: a PASS card whose sources are exactly the current docs. stale: a PASS card that is not (a source moved or was added).
    starter: the room's own unreviewed card. pending: any other card without a PASS."""
    if card is None:
        return "absent"
    if card["pending"]:
        return "starter" if card["review"].startswith("starter") else "pending"
    return "reviewed" if card["sources"] == current else "stale"


def read_state(path, foundation, universal_root):
    """The card at `path` against the files on disk now: {state, review, listed, current, stale, uncovered}. `stale` names a listed
    source whose hash moved or vanished, `uncovered` a current file the card does not list. An unreadable card is absent."""
    current, _ = sources(foundation, universal_root)
    try:
        card = canon.card_doc(path)
    except (canon.CanonError, OSError):
        card = None
    listed = card["sources"] if card else {}
    return {"state": classify(card, current), "review": card["review"] if card else None, "listed": len(listed), "current": len(current),
            "stale": sorted(name for name, sha in listed.items() if current.get(name) != sha),
            "uncovered": sorted(set(current) - set(listed))}
