"""The text of a new project's boot files, ported from the original scaffolder (new_project.py v1.4) so the room needs
nothing outside itself: the foundation pair, canon/BOOT.md, the .gitignore block and the placeholder fill for CLAUDE.md.template.
Only these differ from the original: the frontmatter and footer name this module (`process:scaffold/`, `scaffold.py`), the version is
the room's own, and slug() raises ValueError instead of exiting. Every generated canon file ends with footer(). Frontmatter appears
only under canon/ (the original's canon/ rule): every file fronted here is planned under canon/, so the rule needs no code of its own.
"""
import re
from datetime import datetime, timezone
from pathlib import Path

__version__ = "1 (room-scaffold)"

GITIGNORE_BLOCK = """# The_Repo_Standard.md §1 — verbatim in every repo
_scratch/
trash/
jc-reports/
# legacy names - keep these lines so a stray recreation stays untracked
# (a trailing # is NOT a comment in .gitignore; it becomes part of the pattern)
scratch/
poop/
"""


def slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-")
    if not s:
        raise ValueError("the name reduces to nothing after sanitising")
    return s


def stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


FOOTER_RULE = "Footer rule: one line only, date · session · author · one-line summary."


def footer_date() -> str:
    """M-DD-YY off the machine clock, the date form canon footers use (9-17-26)."""
    d = datetime.now()
    return f"{d.month}-{d.day:02d}-{d:%y}"


def footer() -> str:
    """The one footer line every generated canon file ends with, rule included [OWNER, 9-17-26]."""
    return f"*Last updated: {footer_date()} · scaffold · scaffold.py · Scaffolded · {FOOTER_RULE}*"


def front(t: str, desc: str, create_id: str = "") -> str:
    """`create_id` adds a `create:` line, the provenance stamp the Create Room flow reads back (P46-2); empty adds nothing."""
    made = f"create: {create_id}\n" if create_id else ""
    return f"---\ntype: {t}\ndescription: {desc}\n{made}generated: {{ by: process:scaffold/{__version__.split()[0]}, at: {stamp()} }}\n---\n"



def render_template(path: Path, name: str) -> str:
    """Fill the placeholders this script knows. `name` is the slug, and it is also the group key
    main() registers and the stem of both foundation files plan_files() writes, so `[group-key]`,
    `[Name]` and `[name]` all take it: any other casing would name a file that does not exist.
    The footer placeholders take the scaffold footer's values. Brackets that need a human
    (`[alias]`, `[org]`, `[code dirs]`, prose) are left for one."""
    txt = path.read_text(encoding="utf-8", errors="replace")
    for k in ("{{PROJECT}}", "{{project}}", "{{NAME}}", "{{name}}", "<PROJECT>", "<project>",
              "__PROJECT__", "[PROJECT NAME]", "[PROJECT_NAME]", "[group-key]", "[Name]", "[name]"):
        txt = txt.replace(k, name)
    for k, v in (("[M-DD-YY]", footer_date()), ("[session]", "scaffold"),
                 ("[author]", "scaffold.py"), ("[one-line summary]", "Scaffolded")):
        txt = txt.replace(k, v)
    return txt


BANNERS = """> # 🔴 THIS IS A SET, NOT A DELTA
>
> **Every section exists as a FULL BODY at a named live path.** No file in this set is ever a
> partial, and no file points at a prior *version* of anything. **Section numbers are original and
> never renumbered**; any legacy `§N` citation resolves via the map below, at its new home.
>
> ### THIS SET CARRIES NO ARCHAEOLOGY
>
> Superseded claims are **deleted**, not struck through or annotated. **If a file does not say a
> thing, it does not assert it** — there is no "corrected below" to hunt for, and an absent claim is
> not a gap. Who found what, when, and what it cost lives in `canon/changelog/`.
"""


def skel_project_canon(name: str) -> str:
    """canon/foundation/<name>_Project_Canon.md — the durable project brain, type: index."""
    return (
        front("index", f"{name} Project Canon index: read-first rules, identity, and the map to the canon/project set")
        + f"""# {name} Project Canon v1 — the index

**File:** `{name}_Project_Canon.md` · **Home:** `canon/foundation/` · **Set:** `canon/project/`
**Version:** 1 — scaffolded by the room. **Nothing has been split into the set yet**; every
section below lives in this file. When one outgrows the 20,480-byte cap, move it to
`canon/project/<Section>.md` byte-for-byte and leave a pointer here — that is the split, and it is
the only way a section ever leaves.

{BANNERS}>
> **This document is a project brain, not a state readout. Nothing in it is live state.** Live
> state lives in the newest handoff and is re-derived from git / the database / a live API read at
> session open.

---

## The map — every section, and the file that owns it

| § | Lives in | Currency | Read it when |
|---|---|---|---|
| **§0 Read first** | **this file** | scaffold, standing | every response. Rules, not state. |
| **§1 What {name} is** | **this file** | scaffold, standing | identity, people, locked vocabulary |
| **§6 Lessons + pitfalls** | **this file** | — | before repeating a class of mistake |
| **§7 Rulings of record** | **this file** | — | **before proposing anything** in a subject it covers |
| **§9 Closeout** | **this file** | scaffold, standing | at the end of every working session |

*Numbers are deliberately non-contiguous: §2–§5 and §8 are reserved for sections mature projects grow
into (surfaces, history, working model, active queue, programs). Reserve them; never renumber.*

---

## §0 — Read first, every response

**CURRENCY: scaffold. Standing — these are rules, not state.**

- **FILL IN: the standing rules that bite before anything else has been read.** `BOOT.md` §0 carries
  the short list served first at ignition; their bodies belong here. Keep the two lists in sync.
- **The live system outranks every record** — including a handoff, including your own earlier turn.
  A doc claiming something is built / pushed / merged / live is a *pointer to verify*, not a fact to
  inherit.
- **Run it; do not predict it.** For any negative or empty result, first make the instrument produce
  a positive you know is there.

---

## §1 — What {name} is

**CURRENCY: scaffold. Standing.**

**FILL IN:** what it is, who it is for, who the people are, and the vocabulary that is locked
(names that must be spelled one way, terms that must not be swapped for synonyms).

---

## §6 — Lessons + pitfalls

**FILL IN as they happen; do not pre-populate.** One entry per *class* of mistake, each naming what
it cost. A lesson with no cost attached is a preference.

---

## §7 — Rulings of record

**FILL IN.** Binding unless a later ruling reverses it. One `###` heading per subject; the headings
are the index. Read before proposing anything in a subject it covers.

---

## §9 — Session closeout protocol

**FILL IN:** which reference docs to audit at the end of every working session, and where to record
that they were checked (fresh / stale / refreshed / new version delivered).

---

---

{footer()}
""")


def skel_infrastructure(name: str) -> str:
    """canon/foundation/<name>_Infrastructure.md — accounts, values, deploy surfaces, type: canon."""
    return (
        front("canon", f"{name} infrastructure index — maps accounts, values, deploy surfaces, and the standing rules that fall out of them")
        + f"""# {name} Infrastructure — the index

*Configuration source of truth for {name}: accounts, ownership, values, deploy surfaces, and the
standing rules that fall out of them. **This file is the map. The values live in the set.***

**File:** `{name}_Infrastructure.md` · **Home:** `canon/foundation/` · **Set:** `canon/infra/`
**Version:** v1.0 — scaffolded by the room. Nothing split out yet; §0 below is the whole set.

{BANNERS}>
> **Each file in the set is a full file too. Never land a partial over one.**

---

## ⚠ VOLATILE — the only things in this set that rot

*Everything else is a value: it changes when someone changes it, not with time. Re-derive anything
here from the live system before acting on it (your universal rules doc). **Read <DATE — FILL IN>.***

| Item | State | Where |
|---|---|---|
| *(FILL IN, or delete the row)* | | |

**A row belongs here only if it rots on its own** — a pending verification, an expiring credential,
a "not wired yet" that someone will wire. A value that only changes when a human changes it is not
volatile; it lives in the set.

---

## The map — every section, and the file that owns it

| File (`canon/infra/`) | Owns | Read it when |
|---|---|---|
| *(FILL IN as the set grows — e.g. `Accounts.md`, `Database.md`, `Money.md`, `Email.md`, `Env_Vars.md`)* | | |

---

## Doc boundaries — each fact has exactly one home

| Fact | Home |
|---|---|
| Value · setting · account owner · env name · DNS · deploy config | **this set** |
| Decision · plan · story · the queue | `{name}_Project_Canon.md` |
| Column · policy · RLS | the Schema Bible |
| What changed, when, and why | `canon/changelog/` |
| **Live state — what is done, what is next, where a build stands** | **the newest handoff** |

**State does not live here.** Anything that changes when a phase advances, a row is written, or a
session ends belongs in the newest handoff — not in this set. The VOLATILE block above is the
deliberate, bounded exception, and it carries a read-date for exactly that reason.

---

## §0 — Orientation — the system in one paragraph

**FILL IN:** the stack in one paragraph — what runs where, which accounts own what, how it deploys.
Enough that a cold session knows the shape before it opens a single body file.

---

---

{footer()}
""")


def skel_boot(name: str, create_id: str = "", own=()) -> str:
    """canon/BOOT.md — served first at every ignition, so it scaffolds the whole sequence. `create_id` stamps its frontmatter. `own` names an
    adopted repo's own foundation docs: the read order then lists them, and not the two skeletons an adopt does not write."""
    rules = f"`foundation/{name}_Project_Canon.md` §0" if not own else "this repo's own foundation docs (`foundation/`)"
    reads = ([(f"`foundation/{name}_Project_Canon.md`", "**full** — the standing rules and the identity"),
              (f"`foundation/{name}_Infrastructure.md`", "**full** — small, and its VOLATILE block rots")] if not own else
             [(", ".join(f"`foundation/{doc}`" for doc in own), "**full** — this repo's own, left as they were")])
    reads += [(f"`handoff {name}`", "**full** — the newest handoff. Its MOVE 0 list is yours"),
              ("`CLAUDE.md`, `AGENTS.md`", "**full** — the tree's own layer")]
    table = "\n".join(f"| {chr(97 + i)} | {what} | {how} |" for i, (what, how) in enumerate(reads))
    return (
        front("boot", f"Ignition for {name} — read order and fidelities, the freshness tripwire, the anchor set, and MOVE 0", create_id)
        + f"""# BOOT — {name}

*Returned by `boot {name}`, ahead of the foundation and the universal layer. Read all of it, then
run the sequence below.*

---

## §0 — The standing rules, served first

**These are the ones that bite before you have read anything else. Their bodies and the rest of the
standing set are {rules}.** Keep the two lists in sync.

1. **FILL IN** — the rule this project breaks first when a session skips it.
2. **Run it; do not predict it.** For any negative or empty result, first make the instrument
   produce a positive you know is there.
3. **`grep -F` for any pattern with a backslash.** Plain `grep` silently matches nothing on this
   box: no error, exit 1, indistinguishable from a clean result.

---

## The sequence

**1. `boot {name}`** with `session=`, `arc=`, `what_for=` from your ignition. You are reading its
output. The floor is served whole: your universal docs, in the order your machine config lists them.
Read every part — a boot delivered in parts is not read until all of them are.

⚠ **Run the boot. Do not reason about what it would return.**

**2. Check the freshness tripwire.** Your rules doc (the first universal doc) ends with a one-line `*Last updated: M-DD-YY · …*` footer.
**Expected as of this file: `<FILL IN>`.** Matching means the universal layer is what this file
assumed. Newer is not a failure: read the changelog entry that moved it, then proceed. Older than
expected means say so before doing anything that depends on a rule you cannot see.

**3. Declare your anchor set** at turn 1 with `anchor_set(sid, docs, turn=1)`, then read the echo
back against these lines, one for one. Resolution is all-or-nothing and that echo is the only place
a transcription error is visible.

    <FILL IN: group/path#section, one per line>

**"None, floor only" is a legitimate value** for a session that touches one document, not a skipped
step. Tag the set `[INTENT]` until it has actually been exercised.

**4. Read, in this order, at these fidelities:**

| # | Read | Fidelity |
|---|---|---|
{table}

**Changelog policy:** read the newest 1 in full, stub the next 2 (headings only), index the next 2.
Ignore older entries unless canon points at them.

**5. MOVE 0 — verify, do not inherit (§5.4).** Before building on any claim the handoff makes,
check it: versions, counts, paths, whether a thing that is called landed actually landed. Read
versions and line numbers off live disk; no document in this tree is a source for them.

**6. Report your context inventory.** Part of MOVE 0, not a separate ceremony. Name what you read in
full, what stubbed, what you have only a section of, what you indexed, and what you were told to
leave alone. Give a coverage receipt if you read anything in slices: N of M with no gap.

---

## Carry-forward discipline

- Read the clock off Windows (`date` / `Get-Date`) before writing any time. Never one from memory.
- Status line every reply, last: `turn N · ET · re-anchor X/5 · dest; state; next`.
- **5/5 is `anchor(sid)`**, run first, then a real re-read and a per-document report.
  Withheld is not permission to skip.
- Wait for "Go." Discuss, confirm, build. A general "keep going" is not authority to author canon.
- **Relay:** `Claude_Relay.md`. Write the relay file and stop; the doorbell wakes the seat.
- **A true finding outside this project's scope is still noise.** Findings about the tooling or
  another project go to the owner as one line, unranked, or not at all.
- Prose plans. No plan mode.

**The owner calls the wrap. The session never self-initiates one.**

---

---

{footer()}
""")
