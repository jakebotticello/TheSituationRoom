"""P13-6, the handoff drift review (oc#143; oc room:90259, 119420, 119492; cxs2 room:90243, 90247, 119417; cc1 room:119314,
119480). An OC's handoff is checked before it files: each claim in its generation's notes, and each line of `next`, that
cites a room id or a commit is read against those sources by ONE text-only reviewer from the other vendor, and the
verdicts go into the rendered document. Advisory in v1: a review that fails or passes the ceiling files the document
marked unverified, and never blocks.

    d = Drift(room, requests, render)
    d.start(chair, g, next_)   -> {state: "reviewing", review}: the pending record goes in requests.json's own `reviews`
                                  table, and a thread reviews, renders ONCE, calls the unchanged requests.file() and
                                  says to the chair that it filed, or why not
    d.restore()                at boot, after requests.restore: a review the restart cut short files as unverified

P13-16 (oc#199): the filing is at DRIFT_CEILING_S whatever the reviewer is doing, but the reviewer runs on to
DRIFT_LATE_S. One lock settles each review: the ceiling and the completion cannot both file. A review that finishes after
the ceiling filed is said to the chair as one `late drift review` message, rendered from the claims and sources as they
were: no re-render, no re-file. A restart mid-review drops it.

The daemon resolves every source itself (room:N -> that event's body, a sha -> its bounded `git show`). A quote the
reviewer gives must appear literally in the source it names, or its verdict drops to unsupported (cxs2 room:119417).
"""
import itertools
import json
import os
import re
import subprocess
import tempfile
import threading
import time

from . import cli_path, codex, config, db, ledger, models, roomconfig
from .requests import Refused

VERDICTS = ("contradicted", "unsupported", "checked")       # the order the section lists them in
RANK = {"contradicted": 0, "checked": 1, "unsupported": 2}  # a claim's verdict is its best-ranked row that survives
ROOM_REF = re.compile(r"\broom:\d+\b")
SHA_REF = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")   # a digit and a letter: not a word or a count
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HEAD_CHARS = 300
MIN_QUOTE = 12                                              # shorter proves nothing: "e" is in every source (Fable F3)
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["rows"],
          "properties": {"rows": {"type": "array", "items": {
              "type": "object", "additionalProperties": False, "required": ["claim", "source", "verdict", "quote"],
              "properties": {"claim": {"type": "integer"}, "source": {"type": "string"},
                             "verdict": {"type": "string", "enum": list(VERDICTS)}, "quote": {"type": "string"}}}}}}
INSTRUCTIONS = """You check the claims in a handoff document against the sources they cite. Use no tools: everything
you need is below. Give one row per claim and per source it cites: claim (its number), source (the ref), verdict, quote.
- checked: the source says what the claim says. quote: the line of the source that shows it.
- contradicted: the source says otherwise. quote: the line of the source that contradicts it.
- unsupported: the source says neither, or is not available. quote: "".
A close paraphrase is not a match: "requested" is not "delivered", and "planned" is not "landed". Copy each quote
character for character from the source; a quote not found in it counts as unsupported."""


class ReviewError(Exception):
    """The reviewer ran and gave nothing the room can use. The message is the document's `unverified: <why>`."""


# ---- the claims and their sources ------------------------------------------------------------------------------------
def refs_in(text):
    """The room ids and shas `text` cites, in order, each once."""
    found = sorted([(m.start(), m.group()) for rx in (ROOM_REF, SHA_REF) for m in rx.finditer(text)])
    return list(dict.fromkeys(ref for _, ref in found))


def claims(p, chair, generation, next_, after=0):
    """The rows THIS chair wrote this generation, after its previous handoff's high-water mark `after` (and, by the
    projection's cursor, up to this one): less any retired by `supersedes`, tombstones out, as ledger.render shows them.
    Older rows and other chairs' are never re-checked (owner room:134064). Plus each line of `next` that cites a source.
    Board rows are out (cxs2 room:90247)."""
    gone = {i for n in p["notes"] for i in n["supersedes"]}
    out = [{"where": n["id"], "text": n["ruling"], "refs": n["refs"]} for n in p["notes"]
           if n["chair"] == chair and n["generation"] == generation and not n["none"] and n["id"] not in gone
           and not n["retire"] and int(n["id"][5:]) > after]
    return out + [{"where": "next", "text": line.strip(), "refs": refs_in(line)}
                  for line in next_.splitlines() if refs_in(line)]


def _cut(text, n):
    data = text.encode("utf-8")
    return text if len(data) <= n else data[:n].decode("utf-8", "ignore") + f"\n[cut at {n} bytes]"


def sources(store, refs, git):
    """ref -> its text, or None when the room can't read it: an unknown id, a sha git doesn't know, any other shape, or
    one past DRIFT_PROMPT_BYTES. A commit's text is its message and bounded diff, so a claim about its code has the code
    to be checked against (`--stat` alone proves only that it exists, cxs2 room:119417)."""
    out, used = {}, 0
    for ref in dict.fromkeys(refs):
        text = None
        if ROOM_REF.fullmatch(ref):
            ev = store.get(ref)                       # hot, or an evicted row read back
            if ev is not None:
                text = f"{ev.get('from')} to {', '.join(ev.get('to') or [])} ({ev.get('kind')}):\n{ev.get('body') or ''}"
        elif SHA_REF.fullmatch(ref):
            text = git("show", "--stat", "--patch", "--format=commit %H%n%s%n%n%b", ref)
        if text is not None:
            text = _cut(text, config.DRIFT_SOURCE_BYTES)
            size = len(text.encode("utf-8"))
            text, used = (text, used + size) if used + size <= config.DRIFT_PROMPT_BYTES else (None, used)
        out[ref] = text
    return out


def git_in(repo):
    def git(*args):
        """git's stdout, read to one byte past DRIFT_SOURCE_BYTES, so a huge commit never lands whole (cxqc
        room:120354); sources() cuts it. None when git fails. A timer kills a git that hangs."""
        limit = config.DRIFT_SOURCE_BYTES
        try:
            p = subprocess.Popen(["git", *args], cwd=str(repo), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        except OSError:
            return None
        timer = threading.Timer(15, p.kill)
        timer.start()
        try:
            data = p.stdout.read(limit + 1)
            if len(data) > limit:
                p.kill()
            rc = p.wait()
        finally:
            timer.cancel()
            p.stdout.close()
        if len(data) <= limit and rc != 0:
            return None
        return data.decode("utf-8", "replace")
    return git


def prompt(cl, src):
    out = [INSTRUCTIONS, "", "CLAIMS"]
    for i, c in enumerate(cl, 1):
        out += [f"[{i}] ({c['where']}) {c['text']}", f"    cites: {', '.join(c['refs'])}"]
    out += ["", "SOURCES"]
    for ref, text in src.items():
        out += [f"=== {ref} ===", text if text is not None else "(not available)"]
    return "\n".join(out) + "\n"


# ---- the verdicts ----------------------------------------------------------------------------------------------------
CUT_MARK = re.compile(r"\n?\[cut at \d+ bytes\]\Z")


def evidence(text):
    """What a source says, apart from what the room wrote around it: sources() opens each with one header line it built
    ("<from> to <to> (<kind>):" or "commit <sha>") and ends a cut one with a cut marker. A quote of either proves nothing
    about the claim (cc1#5)."""
    return CUT_MARK.sub("", (text or "").partition("\n")[2])


def judge(cl, src, rows):
    """One verdict per claim: its best-ranked row whose quote, MIN_QUOTE characters or more, is literally in the evidence of
    the source that row names (not the room's own header or cut marker). A checked or contradicted row without one drops to
    unsupported, and a claim with no row at all is unsupported."""
    best = {}
    for r in rows:
        n, ref = r.get("claim"), r.get("source")
        if type(n) is not int or not 1 <= n <= len(cl) or ref not in cl[n - 1]["refs"]:
            continue
        verdict, quote = r.get("verdict"), str(r.get("quote") or "").strip()
        if verdict not in RANK:
            continue
        if verdict != "unsupported" and not (len(quote) >= MIN_QUOTE and quote in evidence(src.get(ref))):
            verdict, quote = "unsupported", ""
        row = {"verdict": verdict, "source": ref, "quote": quote}
        if n not in best or RANK[verdict] < RANK[best[n]["verdict"]]:
            best[n] = row
    return [dict(c, **best.get(i, {"verdict": "unsupported", "source": None, "quote": ""}))
            for i, c in enumerate(cl, 1)]


def section(result):
    """-> (head, lines) for ledger.render's `## Drift review`: the worst verdicts first."""
    if result.get("unverified"):
        return ledger.clip(f"## Drift review: unverified: {result['unverified']}", HEAD_CHARS), []
    got = result["claims"]
    if not got:
        return "## Drift review: no claim in the notes or next cites a room id or commit", []
    n = {v: sum(c["verdict"] == v for c in got) for v in VERDICTS}
    advisory = "advisory, LIMITED: same vendor, different model" if result.get("limited") else "advisory"
    head = (f"## Drift review ({result['reviewer']}, {advisory}): {len(got)} claims, {n['contradicted']} contradicted, "
            f"{n['unsupported']} unsupported, {n['checked']} checked")
    lines = [f"- {c['verdict']} · {c['where']} · {ledger.clip(c['text'])}"
             + (f" · {c['source']}: \"{ledger.clip(c['quote'])}\"" if c["quote"] else "")
             for v in VERDICTS for c in got if c["verdict"] == v]
    return head, lines


# ---- the reviewers: one text-only call, no tools, the prompt on stdin ------------------------------------------------
def reviewer_for(chair):
    """The other vendor from the author's (owner room:90863, note room:91019), and its model. LIMITED review (models.review_mode, P49-8, no
    default Codex build pinned): the machine's one selected vendor, else claude, on an underlying model other than the one the author would run on it."""
    cfg = roomconfig.current()
    if models.review_mode() == "limited":
        vendor = models.selected_vendor() or "claude"
        return vendor, models.reviewer_model(vendor, cfg.model_of(chair, vendor) or models.fallback(vendor))
    vendor = "codex" if chair in cfg.vendor_chairs("claude") else "claude"
    return vendor, config.DRIFT_MODELS[vendor]


def _rows(text):
    try:
        got = json.loads(text)
    except (TypeError, ValueError):
        raise ReviewError("the reviewer's answer is not JSON") from None
    rows = got.get("rows") if isinstance(got, dict) else None
    if not isinstance(rows, list):
        raise ReviewError("the reviewer's answer has no rows")
    return [r for r in rows if isinstance(r, dict)]


def _ran(done, what):
    if done.returncode != 0:
        raise ReviewError(f"{what} exited {done.returncode}: {(done.stderr or '').strip()[-300:]}")
    return done.stdout


def run_codex(model, text, timeout, run=subprocess.run):
    """`codex exec` on the room's pinned binary as probed (room:119413): no user config, so no MCP server; no session
    file; a read-only sandbox in a throwaway folder; the verdict rows forced by --output-schema. The answer is the last
    agent_message in its JSONL."""
    try:
        exe = codex.pinned_exe()
    except codex.CodexError as e:
        raise ReviewError(str(e)) from None
    with tempfile.TemporaryDirectory(prefix="room-drift-") as cwd:
        schema = os.path.join(cwd, "schema.json")
        with open(schema, "w", encoding="utf-8") as fh:
            json.dump(SCHEMA, fh)
        out = _ran(run([exe, "exec", "--skip-git-repo-check", "--ignore-user-config", "--ephemeral",
                        "-s", "read-only", "-C", cwd, "-m", model, "--json", "--output-schema", schema, "-"],
                       input=text, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                       creationflags=NO_WINDOW), "codex exec")
    answer = None
    for line in out.splitlines():
        try:
            item = (json.loads(line) or {}).get("item") or {}
        except (ValueError, AttributeError):
            continue
        if item.get("type") == "agent_message":
            answer = item.get("text")
    if answer is None:
        raise ReviewError("codex exec gave no answer")
    return _rows(answer)


def run_claude(model, text, timeout, run=subprocess.run):
    """`claude -p` with no tools, no MCP server, no settings, hooks or CLAUDE.md (--safe-mode), no session file, in a
    throwaway folder; the verdict rows forced by --json-schema."""
    exe = cli_path.find("claude")
    if exe is None:
        raise ReviewError("claude is not on PATH or in %USERPROFILE%\\.local\\bin")
    with tempfile.TemporaryDirectory(prefix="room-drift-") as cwd:
        out = _ran(run([exe, "-p", "--model", model, "--safe-mode", "--tools", "", "--strict-mcp-config",
                        "--no-session-persistence", "--output-format", "json", "--json-schema", json.dumps(SCHEMA)],
                       input=text, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, creationflags=NO_WINDOW), "claude -p")
    try:
        got = json.loads(out)
    except ValueError:
        raise ReviewError("claude -p gave no JSON result") from None
    if not isinstance(got, dict) or got.get("is_error"):
        raise ReviewError(f"claude -p failed: {str(got.get('result') if isinstance(got, dict) else got)[:300]}")
    if isinstance(got.get("structured_output"), dict):
        return _rows(json.dumps(got["structured_output"]))
    return _rows(got.get("result"))


RUNNERS = {"codex": run_codex, "claude": run_claude}


# ---- the pending review, and the one thread per handoff that files it ------------------------------------------------
def _after(seconds, fn):
    timer = threading.Timer(seconds, fn)
    timer.daemon = True
    timer.start()


class Drift:
    def __init__(self, room, requests, render, repo=None, runners=None, spawn=None, clock=time.time, timer=None):
        """`render`: (chair, g, next, oc, drift) -> {doc, changelog}, the room's handoff render. `spawn` runs the review
        off the tool's thread (a daemon thread; tests run it inline). `timer(seconds, fn)` runs the ceiling's filing."""
        self.room, self.requests, self.render, self.clock = room, requests, render, clock
        self.git = git_in(repo or config.PROJECT_DIR)
        self.runners = runners or RUNNERS
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, name="drift-review", daemon=True).start())
        self.timer = timer or _after
        self._lock = threading.Lock()
        self._runs = itertools.count(1)
        self._filed = {}            # run -> the request id it filed (None: it did not file), under `_lock`

    def start(self, chair, generation, next_):
        """Each start is its own `run`, so a re-handoff in the same generation (after "Hand off again") settles afresh."""
        key = f"{chair}-g{generation}"
        rec = {"key": key, "run": next(self._runs), "chair": chair, "generation": generation, "next": next_,
               "started_at": self.clock()}
        if self.requests.put_review(key, rec) is not None:
            return {"state": "reviewing", "review": key, "joined": True}
        self.timer(config.DRIFT_CEILING_S, lambda: self._ceiling(rec))     # first: a raise below still files at the ceiling
        vendor, model = reviewer_for(chair)
        db.record(self.room.log, self.room.store, frm="room", to=[chair], kind="system", arc=self.room._arc(chair),
                  body=f"{chair} g{generation}: the handoff is being checked by {vendor} {model} before it files (at "
                       f"most {config.DRIFT_CEILING_S} s)",
                  meta={"event": "handoff_reviewing", "chair": chair, "generation": generation, "review": key})
        self.spawn(lambda: self._run(rec))
        return {"state": "reviewing", "review": key,
                "note": "not filed yet: the room says to you when it files, and until then your handoff is not filed"}

    def restore(self):
        for rec in self.requests.reviews().values():
            self._file(rec, {"unverified": "the room restarted while reviewing"})
        for chair in {row["chair"] for row in self.requests.late().values() if not row.get("sent")}:
            self.release(chair)         # a restart between the activation and the release

    def _run(self, rec):
        try:
            result = self._check(rec)
        except subprocess.TimeoutExpired:
            result = {"unverified": f"the reviewer passed the {config.DRIFT_LATE_S} s limit"}
        except Exception as e:                 # noqa: BLE001 — advisory: any failure files the document unverified
            result = {"unverified": f"{type(e).__name__}: {e}"}
        result["seconds"] = round(self.clock() - rec["started_at"], 1)
        with self._lock:
            if rec["run"] not in self._filed:
                self._filed[rec["run"]] = self._file(rec, result)
                return
            request = self._filed[rec["run"]]
        self._late(rec, result, request)

    def _ceiling(self, rec):
        """The ceiling's filing: unverified, so the successor is never held. A review that already filed leaves it."""
        with self._lock:
            if rec["run"] not in self._filed:
                self._filed[rec["run"]] = self._file(rec, {
                    "unverified": f"the reviewer passed the {config.DRIFT_CEILING_S} s ceiling",
                    "seconds": round(self.clock() - rec["started_at"], 1)})

    def _late(self, rec, result, request):
        """A review that finished after the ceiling filed: its verdicts, labeled with the request that filed unverified,
        HELD (requests.put_late, so a restart keeps it) for the generation after the one it reviewed, never said to the
        outgoing one (oc#225). Nothing when that did not file or the review failed too."""
        chair, g = rec["chair"], rec["generation"]
        if request is None or result.get("unverified"):
            return
        head, lines = section(result)
        body = "\n".join([f"late drift review for {chair} g{g} ({request}): {head.lstrip('# ')}", *lines])
        self.requests.put_late(request, {"chair": chair, "generation": g, "body": body, "review": rec["key"],
                                         "request": request, "result": result})
        self.release(chair)

    def release(self, chair):
        """Say each held late verdict for `chair` once, to the occupant now current, when that is a later generation than
        the one reviewed; the outgoing generation never gets it, and with no successor the row waits. The row is claimed
        (marked sent, durably) before the say, so a restart or a repeated activation sends it at most once."""
        cur = self.requests.occ.ref(chair)
        if cur is None:
            return
        for key, row in self.requests.late().items():
            if row["chair"] != chair or row.get("sent") or cur.generation <= row["generation"]:
                continue
            if self.requests.claim_late(key) is None:
                continue
            db.record(self.room.log, self.room.store, frm="room", to=[chair], kind="say", arc=self.room._arc(chair),
                      body=row["body"], meta={"event": "handoff_reviewed_late", "chair": chair,
                                              "generation": row["generation"], "to_generation": cur.generation,
                                              "review": row["review"], "request": row["request"],
                                              "result": row["result"]})

    def _check(self, rec):
        chair, g = rec["chair"], rec["generation"]
        store = self.room.store
        cl = claims(ledger.project(store, self.room._arc(chair), own=(chair, g), **ledger.handoff_bound(store, chair, g)),
                    chair, g, rec["next"], after=ledger.prev_cursor(store, chair, g))
        if not cl:
            return {"claims": []}
        src = sources(self.room.store, [r for c in cl for r in c["refs"]], self.git)
        left = rec["started_at"] + config.DRIFT_LATE_S - self.clock()
        if left <= 0:
            raise subprocess.TimeoutExpired("sources", config.DRIFT_LATE_S)
        vendor, model = reviewer_for(chair)
        return {"reviewer": f"{vendor} {model}", "limited": models.review_mode() == "limited",
                "claims": judge(cl, src, self.runners[vendor](model, prompt(cl, src), left))}

    def _file(self, rec, result):
        """Render once with the verdicts and file through the unchanged requests.file(): its snapshot is the only
        document a candidate starts from. The chair is told either way. -> the request it filed, or None."""
        chair, g = rec["chair"], rec["generation"]
        head, lines = section(result)
        request = None
        try:
            cur = self.requests.occ.ref(chair)
            if cur is None or cur.generation != g:
                raise Refused(f"generation {g} no longer holds {chair}")
            got = self.render(chair, g, rec["next"], True, (head, lines))
            out = self.requests.file(chair, "self", got["doc"], changelog=got["changelog"])
            request = out["request"]
            body =f"{chair} g{g}: your handoff is filed as {out['request']} ({out['state']}). {head.lstrip('# ')}"
        except Refused as e:
            body = f"{chair} g{g}: your handoff did not file: {e}. Hand off again."
        except Exception as e:                 # noqa: BLE001 — told to the chair, never raised into a thread
            body = f"{chair} g{g}: your handoff could not render or file: {type(e).__name__}: {e}. Hand off again."
        finally:
            self.requests.put_review(rec["key"], None)
        db.record(self.room.log, self.room.store, frm="room", to=[chair], kind="say", arc=self.room._arc(chair),
                  body=body, meta={"event": "handoff_reviewed", "chair": chair, "generation": g, "review": rec["key"],
                                   "result": result})
        return request
