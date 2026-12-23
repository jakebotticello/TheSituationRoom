"""oc#188: the room's own Fable review (owner room:141134; REV room:140370; oc room:140414, 141379). One source file, at
the bytes the caller names, read by a model with read-only tools, and written to the room's reviews folder. fable.py's
worker calls it; nothing here records anything in the room log.

    review(path, sha, focus, run, folder) -> (status, detail, review, model)
        reviewed   review is the file written (or the one already on file for these bytes); detail is its path
        stale      the bytes on disk aren't sha; no model ran
        failed     detail says why; nothing is written

A source file gets a normal adversarial bug review [owner room:47790], a .md a review for the defects of a document (orch
room:1600161); everything after that task is one prompt. An answer with no ```findings index is a model turn
that ended early (room:139631), so it is failed and never written. A review already on file for these bytes is returned
with no model call, so a restart between the review and its outcome event never pays twice.
"""
import datetime
import hashlib
import os
import re
import subprocess
import time

from . import config

BODY_MAX = 500_000             # chars sent to the model; a larger file fails rather than being reviewed in part
FINDINGS_BYTES = 1024
TAIL = 400
# Explicit wall phrases, not bare words: "quota.py", "balance.py:429" or "insufficient permissions" in a failed run's output is
# not a wall and must not spend the fallback (cc1#9; REV room:201372). None is a captured CLI string: a wall seen live extends this.
QUOTA_WALL = re.compile(
    r"credit balance|out of (?:extra )?(?:usage|credits?)|usage limit|rate[ _]limit(?:ed| exceeded| reached|_error)"
    r"|quota (?:exceeded|reached)|exceeded (?:your |the )?(?:current )?quota|insufficient[ _](?:credits?|quota|balance|funds)"
    r"|overloaded_error|(?:api|server|service) is overloaded|\b(?:http|status|error)[ :]*429\b", re.I)
FOCUS_MAX = 300
READ_BYTES = 48 * 1024         # the most of one review the `fable` tool's read op serves
SEVERITIES = tuple("123456")
FENCE_ROW = re.compile(r"F\d+ *\| *[^|]*\| *\S.*")
TOOLS = "Read,Grep,Glob"       # --safe-mode keeps the built-in tools; only --tools narrows them (REV room:143395)
# orch#108 (REV room:584636, canary room:584588): --restricted keeps the tools inside the cwd, and no prompt asks to leave it.
# Every attempt, the fallback model's too, carries it; a CLI that doesn't know an option exits non-zero, which is never a
# quota wall, so the review fails closed and no unrestricted attempt follows.
RESTRICT = ("--restricted", "--permission-prompts", "none")

CODE_TASK = """You are reviewing one source file adversarially, for defects: bugs, wrong logic, unhandled failure paths,
races, resource leaks, security holes, and comments or docstrings that contradict the code. Report what you find; do
not fix it, and do not comment on style, naming or formatting. For each finding, quote the line, say what input or
state triggers it, and say what goes wrong."""
# engi3#14 (orch room:1600161): a .md is rules and records people and agents act on, so it has its own defects.
DOC_TASK = """You are reviewing one Markdown document adversarially, for defects a reader acting on it would hit:
contradictions within it or with the files it cites, unclear authority or procedure (who may do what, in what order, on
what condition), and statements of fact that don't match the repository. Report what you find; do not fix it, and do not
comment on style, wording or formatting. For each finding, quote the line, say what a reader would do on it, and say what
goes wrong."""

PROMPT = """{task} The whole file is below. Your tools are read-only: write, edit or run
nothing. If you find nothing, say so plainly and stop: padding a review to look thorough is the failure mode.

{focus}LAST, after your prose, emit an index of your findings, exactly like this and nothing else in it:

```findings
F1 | 1 | one-line claim, no markdown, 140 chars max
F2 | 3 | another claim
```

- One line per finding a reader could take or reject separately.
- The middle field is your severity hint, 1, 2 or 3: 1 breaks data, a user or the running system; 2 is wrong on a path
  real use hits; 3 is latent or rare. It is a hint; the reader rules on each finding.
- Every finding in the block must already be in your prose; the prose is the record and the block indexes it.
- If you found nothing, emit the fence with no lines in it.

You are a reviewing model, not a session or a seat in this project. Emit no turn report, change manifest or relay
status line (nothing containing "Relay Sent" or "Relay Read"), and no seat label such as CC, OC or CX. End the review
with exactly one byline on its own final line, and nothing after it:

    -- Frank the Fable Flibbertygibbiter

{where} Read sibling files from there.

--- SOURCE FILE: {name} ---
{body}
"""


def fence(text):
    """The review's findings index, or None when it has no complete one (REV room:141423): the last line that is exactly
    ```findings, closed by a line that is exactly ```, with every line between blank or a row `F<n> | <severity> |
    <claim>` whose severity is a digit 1-6 and whose ids are all different. An open fence, another fence, or prose inside it
    credits nothing. Over FINDINGS_BYTES it keeps whole rows
    and a closed fence, with the cut named on a line after it (QCA F5 room:144239: a byte cut left the fence open)."""
    lines = [line.strip() for line in text.splitlines()]
    start = max((i for i, line in enumerate(lines) if line == "```findings"), default=None)
    end = next((i for i in range(start + 1, len(lines)) if lines[i] == "```"), None) if start is not None else None
    if end is None:
        return None
    rows = [line for line in lines[start + 1:end] if line]
    if not all(FENCE_ROW.fullmatch(r) for r in rows):
        return None
    cells = [r.split("|", 2) for r in rows]
    # A machine-read index (A6): the severity is a digit 1-6 and an id names one finding. The prompt asks for 1-3, but the
    # saved reviews carry 1,663 rows of 4, 5 and 6 (counted 10-2), and a stricter reading would discard those reviews.
    if any(c[1].strip() not in SEVERITIES for c in cells) or len({c[0].strip() for c in cells}) != len(cells):
        return None
    def size(got):
        return len("\n".join(["```findings", *got, "```"]).encode("utf-8"))
    kept = list(rows)
    while len(kept) > 1 and size(kept) > FINDINGS_BYTES:
        kept.pop()
    if size(kept) > FINDINGS_BYTES:                        # one row alone is over: keep it, its claim cut to fit (cc1#10), for
        room_for_claim = FINDINGS_BYTES - size([""]) - len("…".encode("utf-8"))      # an empty fence would read as no findings
        kept = [kept[0].encode("utf-8")[:room_for_claim].decode("utf-8", "ignore") + "…"]
    block = "\n".join(["```findings", *kept, "```"])
    return block if kept == rows else f"{block}\n[cut to {len(kept)} of {len(rows)} findings at {FINDINGS_BYTES} bytes]"


def findings(review):
    """The review file's ```findings index, or None when the file has none or can't be read."""
    try:
        with open(review, encoding="utf-8", errors="replace") as fh:
            return fence(fh.read())
    except (OSError, TypeError):
        return None


def name_for(path, sha):
    """The review's file name: parent, file and sha, so every distinct set of bytes keeps its own review."""
    return f"{os.path.basename(os.path.dirname(path)) or 'root'}_{os.path.basename(path)}_{sha[:12]}.md"


def _on_file(out, sha):
    try:
        with open(out, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return False
    return f"reviewed_sha256: {sha}\n" in text and fence(text) is not None


def _budget_wall(text):
    return QUOTA_WALL.search(text or "") is not None


def _attempt_row(tag, model, attempt, reason, started):
    """One usage-receipt row (room/receipts.py, schema v1) for one model call: when and how long, never tokens. The CLI is
    run with text output, so no usage reaches the room; a token figure waits on a verified `--output-format json`."""
    now = time.time_ns()
    return {"key": f"reviewer:{tag}:{model}:{attempt}:{now:x}", "kind": "turn", "source": "reviewer", "ts": now // 1_000_000,
            "model": model, "index": attempt, "reason": reason,
            "duration_ms": round((time.monotonic() - started) * 1000)}


def work_root(path):
    """-> (cwd, found): the nearest ancestor of the file holding a .git, a directory or a worktree's pointer file (never
    followed to main), so the model's sibling reads resolve in the tree the file is in. With none, the file's own folder
    and found False. The daemon's cwd is never inherited (P11-28)."""
    here = os.path.dirname(os.path.abspath(path))
    d = here
    while not os.path.exists(os.path.join(d, ".git")):
        up = os.path.dirname(d)
        if up == d:
            return here, False
        d = up
    return d, True


def call_model(prompt, run, deadline, receipt=None, tag="", cwd=None):
    """Each model in config.FABLE_MODELS in turn, the prompt on stdin, `run` started in `cwd`. The next model is tried only
    when the error reads as a quota or credit wall; anything else would fail the same way twice. -> (model, text) or
    (None, why). A run past the deadline raises subprocess.TimeoutExpired out of `run`. `receipt(row)` hears each attempt:
    ok (it answered; the findings fence is judged after), quota, failed or timeout."""
    why = "no model attempted"
    for attempt, model in enumerate(config.FABLE_MODELS, 1):
        left = deadline - time.monotonic()
        if left <= 0:
            return None, f"{why}; no time left under the {config.FABLE_CEILING_S} s ceiling"
        started = time.monotonic()
        try:
            rc, out, err = run(["claude", "-p", "--model", model, "--safe-mode", "--tools", TOOLS, "--strict-mcp-config",
                                "--no-session-persistence", *RESTRICT], left, prompt.encode("utf-8"), cwd=cwd)   # no transcript (QCA F1)
        except subprocess.TimeoutExpired:
            if receipt:
                receipt(_attempt_row(tag, model, attempt, "timeout", started))
            raise
        out, err = out.strip(), err.strip()
        if rc == 0 and out:
            if receipt:
                receipt(_attempt_row(tag, model, attempt, "ok", started))
            return model, out
        why = f"{model}: rc={rc}, stdout {out[-TAIL:]!r}, stderr {err[-TAIL:]!r}"
        wall = _budget_wall(err + " " + out)
        if receipt:
            receipt(_attempt_row(tag, model, attempt, "quota" if wall else "failed", started))
        if not wall:
            break
    return None, why


def review(path, sha, focus, run, folder, receipt=None):
    out = os.path.join(folder, name_for(path, sha))
    if _on_file(out, sha):
        return "reviewed", out, out, None
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as e:
        return "failed", f"the file can't be read: {e}", None, None
    if hashlib.sha256(data).hexdigest() != sha:
        return "stale", "the bytes moved before the run, so nothing ran", None, None
    body = data.decode("utf-8", "replace")
    if len(body) > BODY_MAX:
        return "failed", f"the file is {len(body):,} characters, over the {BODY_MAX:,} a review reads whole", None, None
    full = os.path.abspath(path)
    cwd, found = work_root(full)
    where = f"Your working directory is {cwd}." if found else f"No git root holds this file, so your working directory is its folder, {cwd}."
    prompt = PROMPT.format(task=DOC_TASK if full.lower().endswith(".md") else CODE_TASK, name=full, where=where, body=body,
                           focus=f"The approver asks you to look especially at: {focus}\n\n" if focus else "")
    model, text = call_model(prompt, run, time.monotonic() + config.FABLE_CEILING_S, receipt, sha[:12], cwd)
    if model is None:
        return "failed", text, None, None
    if fence(text) is None:
        return "failed", f"{model} answered with no findings index, so it is not a review: {text[:TAIL]!r}", None, model
    now = datetime.datetime.now(config.ET)
    header = (f"---\ntype: review\nmodel: {model}\nreviewed_file: '{path.replace(chr(39), chr(39) * 2)}'\n"
              f"reviewed_sha256: {sha}\nreviewed_at: '{now.isoformat(timespec='minutes')}'\n"
              + (f"focus: '{focus.replace(chr(39), chr(39) * 2)}'\n" if focus else "")
              + f"---\n\n# Fable review of {os.path.basename(path)} by {model}\n\n")
    os.makedirs(folder, exist_ok=True)
    tmp = f"{out}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(header + text + "\n")
    os.replace(tmp, out)
    return "reviewed", out, out, model
