"""The Desk fold (P55-8 stage 1b.1, orch#531): the asks to the owner that are not yet irrevocably closed, with their answers in log order,
fed by every upsert (Store.register_fold, BEFORE the replay, no cap). Every Desk reader (the Desk gate, retag, silence, the pager and
the steward export) takes its open set from `desk.open_set`: the fold while one is registered and no desk_fold error is named, else the
log's own all-arc read, else the hot events (no cold reader means nothing was evicted). None reads the hot desk rows, so a later
stage can evict them. A throttled cross-check (`check`, ORACLE_S) compares the fold with the log's own read and counts what it saw.

What it keeps, and why that is enough to run the Desk's own judgment unchanged:
  · an ask is kept as its whole event dict (a room ask to "jake"), so `_ask_row`, `closes`, `approvable`
    and `ask_files` read exactly what they read from the Store; no field list to lose a row through. The Eager rule "a state keeps
    fields, never the event dict" is deliberately broken here, for the open set only: the tally reports retained ask and answer
    counts, and a later stage compacts the record if they are large (trigger: that count).
  · every answer to a kept ask, in log rowid order, role-dependent ones included: `closes` reads the LIVE role table, so a chair's
    answer can close an item now and stop closing it after a seat change. Nothing is dropped on a guess about who is addressed.
  · an ask leaves only when EVERY item row (each parsed item, and the unparsed "X" row when there is one) is closed by an
    IRREVOCABLE answer (desk.irrevocable: the owner's, an import, a withdrawal, an administrative close). That closure holds under any
    role table, so the ask can never show on the Desk again.
An answer whose ask the Store has never seen (the ask's publish failed; db.catch_up delivers it later) is held in `early`, at most
EARLY_MAX refs, and judged when the ask arrives; any other answer whose ask is not kept (not to the owner, or already gone) is ignored.
An answer that publishes after a later one is placed by its rowid, so a list always reads as the log's own. Room events are
append-only: a republish under the desk key raises StoreError, as for the mail fold. An ask the Desk hides (`desk.on_desk`: a push
approval's) is kept for the pager, which pages it: `desk.desk_rows` leaves it out of every Desk row.

The cross-check compares, on a stable sample only (the desk key's revision and the config object unchanged, and every row the log
returned already published), the fold's pair (asks, {ask id: answers}) with the log's own all-arc read (Log.jake_asks_all, arc NULL
included, answers in rowid order), through the SAME helpers the readers call: the Desk rows (with the clock-only age left out),
retag's open tops and the owner wait per arc (silence._jake_wait). A SQL error is an error, never agreement; a mismatch names the
reader and is counted, never a body. `nonzero`, `nonempty_tops` and `nonempty_wait` count the samples where the reader had something to
compare; the held incident map and the answered serving are not compared here.
"""
import time

from . import desk, roomconfig
from .projections import Eager, _noop

ORACLE_S = 600          # the log cross-check runs at most this often, on a stable sample
EARLY_MAX = 256         # refs whose answers are held for an ask the Store has not seen; past it the oldest is dropped, loudly
# The tally is Store.desk_fold (store.py owns its keys: no deskfold import there).


def name_error(store, detail):
    """Name a desk_fold error unless one is standing: the first names what broke, and the counters keep the rest."""
    if "desk_fold" not in store.errors:
        store.set_error("desk_fold", detail)


def _rowid(e):
    n = str(e.get("id", "")).partition(":")[2]
    return int(n) if n.isdigit() else 0


def _ordered(answers, e):
    """`answers` (already in rowid order) with `e` placed by its rowid: a new list."""
    out = [*answers, e]
    if len(out) > 1 and _rowid(out[-2]) > _rowid(e):         # a late publish: the only append that is out of order
        out.sort(key=_rowid)
    return out


def _insert(answers, e):
    """`_ordered` in place."""
    answers.append(e)
    if len(answers) > 1 and _rowid(answers[-2]) > _rowid(e):
        answers.sort(key=_rowid)


class DeskFold(Eager):
    def __init__(self, store):
        self.store = store
        self.asks = {}          # ask id -> the ask event (whole dict), in log order
        self.answers = {}       # ask id -> its answer events, in rowid order
        self.tags = {}          # ask id -> its item tags (desk._item_rows)
        self.early = {}         # ask id the Store has not seen -> the answers that beat it, oldest ref first, each list in rowid order
        self.oracle_at = None   # time.monotonic() of the last log cross-check

    @staticmethod
    def _closed(ask, tags, answers):
        """Whether the irrevocable answers among `answers` close every item of `ask`: it can never show on the Desk again."""
        sure = [a for a in answers if desk.irrevocable(a)]
        return all(desk.answered(sure, ask, tag) is not None for tag in tags)

    def prepare(self, e):
        if not desk._is_room(e):
            return _noop
        kind = e.get("kind")
        if kind == "ask":
            return self._ask(e)
        if kind == "answer":
            return self._answer(e)
        return _noop

    def _ask(self, e):
        """prepare for an ask: keep it, unless the answers that beat it already close it. An ask that is not to the owner is never kept,
        and the answers held for it are dropped."""
        eid = e["id"]
        hash(eid)               # Eager's contract: whatever can raise happens here, before the Store mutates anything
        if "jake" not in (e.get("to") or []):
            return (lambda: self.early.pop(eid, None)) if eid in self.early else _noop
        tags = tuple(row["tag"] for row in desk._item_rows(e))
        early = self.early.get(eid, [])
        closed = self._closed(e, tags, early)

        def apply():
            self.early.pop(eid, None)
            if not closed:
                self.asks[eid], self.answers[eid], self.tags[eid] = e, list(early), tags
        return apply

    def _answer(self, e):
        """prepare for an answer: judge each kept ask it refs, and hold it for a room ref the Store has not seen."""
        plan, early = [], []
        for ref in e.get("refs") or []:
            if not isinstance(ref, str):
                continue
            if ref in self.asks:
                plan.append((ref, self._closed(self.asks[ref], self.tags[ref], _ordered(self.answers[ref], e))))
            elif ref.startswith("room:") and not self.store.known(ref):   # its publish failed: catch_up brings the ask later
                early.append(ref)
        if not plan and not early:
            return _noop

        def apply():
            for ref, closed in plan:
                if ref not in self.asks:
                    continue                                    # a repeated ref, after the ask already left
                if closed:
                    del self.asks[ref], self.answers[ref], self.tags[ref]
                else:
                    _insert(self.answers[ref], e)
            self._hold(e, early)
        return apply

    def _hold(self, e, refs):
        """Hold `e` under each of `refs`; past EARLY_MAX drop the oldest, counted and named (a silent drop leaves an ask open)."""
        for ref in refs:
            _insert(self.early.setdefault(ref, []), e)
        while len(self.early) > EARLY_MAX:
            del self.early[next(iter(self.early))]
            self.store.desk_fold["early_dropped"] += 1
            name_error(self.store, "early answer dropped")

    def pair(self):
        """(the Desk's asks, {ask id: answers in log order}) as copies: what desk.desk_rows takes, so an ask the Desk hides is left
        out. Call under the store's lock."""
        asks = [ev for ev in self.asks.values() if desk.on_desk(ev)]
        return asks, {ev["id"]: list(self.answers[ev["id"]]) for ev in asks if self.answers[ev["id"]]}

    def candidates(self):
        """Every kept ask in log order, the hidden ones included: the pager's input. Call under the store's lock."""
        return list(self.asks.values())


def ageless(rows):
    """Desk rows without age_s, which moves with the clock: the form two reads are compared in."""
    return [{k: v for k, v in row.items() if k != "age_s"} for row in rows]


def outputs(asks, answers, rows=None):
    """What each Desk reader reads from (asks, answers), through the helpers the readers call. `rows`: the Desk rows when the caller
    already has them for exactly this pair."""
    rows = desk.desk_rows(asks, answers) if rows is None else rows
    arcs = sorted({row.get("arc") for row in rows}, key=lambda arc: (arc is None, str(arc)))
    return {"rows": ageless(rows),
            "tops": desk.open_tops(rows),
            "wait": {arc: desk.open_wait(rows, arc) for arc in arcs}}


def _compare(tally, want, got, prefix=""):
    """Count one comparison; -> the names of the readers that differ."""
    bad = [name for name in want if want[name] != got[name]]
    tally[prefix + "compared"] += 1
    tally[prefix + "nonzero"] += bool(want["rows"])
    tally[prefix + "nonempty_tops"] += any(n > 0 for n in want["tops"].values())
    tally[prefix + "nonempty_wait"] += any(want["wait"].values())
    if bad:
        tally[prefix + "mismatched"] += 1
        for name in bad:
            tally["readers"][prefix + name] = tally["readers"].get(prefix + name, 0) + 1
    return bad


def check(store, log, rev, cfg, shown):
    """One pass after the Desk gate served `shown` rows from the fold at desk revision `rev` under config `cfg`: the retained-size
    tally, then the throttled log cross-check. Nothing is returned; a failure of the cross-check is counted and named, never the
    gate's. Raises only what the caller counts."""
    tally, fold = store.desk_fold, store.eager("desk")
    if fold is None:
        return
    with store.lock:                # what the fold holds, the Desk's hidden asks included (pair() leaves those out)
        tally["retained_asks"], tally["retained_answers"] = len(fold.asks), sum(len(a) for a in fold.answers.values())
    tally["retained_not_shown"] = tally["retained_asks"] - shown
    try:
        _oracle(store, log, fold, rev, cfg)
    except Exception as e:                                          # noqa: BLE001: the oracle's failure is not the gate's
        tally["oracle_errors"] += 1
        name_error(store, f"log cross-check failed: {type(e).__name__}")


def _oracle(store, log, fold, rev, cfg):
    """The fold against the log's own all-arc read, at most every ORACLE_S. A pending publish skips the pass, unstamped. The sample
    is stable when, after the read and under one store lock, the desk key is still at `rev`, the config is `cfg`, and every ask and
    answer the log returned is published: a row committed but not yet published is unknown, and a row published since `rev` moves
    the revision, so no row the read saw can be missing from the fold's side. A raise (the SQL read) is `check`'s to count."""
    tally = store.desk_fold
    if log is None or log.pending or (fold.oracle_at is not None and time.monotonic() - fold.oracle_at < ORACLE_S):
        return
    fold.oracle_at = time.monotonic()
    asks, answers = log.jake_asks_all()
    with store.lock:
        stable = (store.key_revision(("desk",)) == rev and roomconfig.current() is cfg
                  and all(store.known(ev["id"]) for ev in asks)
                  and all(store.known(a["id"]) for held in answers.values() for a in held))
        pair = fold.pair() if stable else None
    if pair is None:
        tally["oracle_inconclusive"] += 1
        return
    bad = _compare(tally, outputs(asks, answers), outputs(*pair), prefix="oracle_")
    if bad:
        name_error(store, f"the fold's read differs from the log's: {', '.join(bad)}")
