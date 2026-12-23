"""The board and Desk passes' change gates (R2, outside review 03 §R2, REV room:163019).

Each pass used to fold the whole log every few seconds and publish the result. A gate folds only when what its output reads
has changed, and the store publishes only a changed output (store.set_board, store.set_desk):

    BoardGate(store).run(roster, problems)    folds when the board events, the live-chair set or the problems moved
    DeskGate(store, log).run()                re-folds when a room ask or answer or the live config moved; every pass refreshes the ages
                                              (on a re-fold it serves the rows of the Desk's open set, desk.open_set, and runs the
                                              fold's log cross-check, deskfold.check, beside it)

The change keys are read BEFORE the events, so an upsert landing in between only costs one extra fold next pass.
"""
from . import board, desk, deskfold, roomconfig


class BoardGate:
    def __init__(self, store):
        self.store, self._key = store, None

    def run(self, roster, problems):
        """-> whether it folded. build_board reads the board events, which rows are live, and the problems line, nothing else."""
        live = frozenset({r.get("session_id") for r in roster} | {r.get("chair") for r in roster if r.get("chair")})
        key = (self.store.key_revision(("event", "board")), live, tuple(problems))
        if key == self._key:
            return False
        self.store.set_board(board.build_board(board.events(self.store), roster, problems))
        self._key = key
        return True


class DeskGate:
    def __init__(self, store, log=None):
        self.store, self.log, self._rev, self._cfg, self._rows = store, log, None, None, None

    def run(self):
        """-> whether it re-folded. The cached rows carry the ages of the fold; each pass hands the store NEW rows with the
        age as of now, and the store publishes only when another field changed. Who an ask was addressed to is read from the
        live config (desk.closes), which seatreg re-freezes in place, so a new snapshot re-folds too."""
        rev, cfg = self.store.key_revision(("desk",)), roomconfig.current()
        folded = rev != self._rev or cfg is not self._cfg or self._rows is None
        if folded:
            self._rows = self._served(rev, cfg)
            self._rev, self._cfg = rev, cfg
        self.store.set_desk([dict(row, age_s=desk._age_s(row["written_at"])) for row in self._rows])
        return folded

    def _served(self, rev, cfg):
        """The rows the Desk publishes come from the Desk's open set (desk.open_set: the fold, else the log's own read), and the
        fold's log cross-check runs beside the pass, never in it: a failure is counted and named under errors.desk_fold, which also
        moves every reader to the log until restart. No fold registered serves the log and is named too."""
        if self.store.eager("desk") is None:
            self.store.desk_fold["errors"] += 1
            deskfold.name_error(self.store, "no desk fold is registered: the log's open set is served")
        rows = desk.desk_rows(*desk.open_set(self.store))
        named = self._named()
        try:
            deskfold.check(self.store, self.log, rev, cfg, len(rows))
        except Exception as e:                                      # noqa: BLE001: counted and named, never the Desk's failure
            self.store.desk_fold["errors"] += 1
            deskfold.name_error(self.store, f"cross-check: {type(e).__name__}: {e}")
        if not named and self._named():
            # The check named the error beside these rows, and naming moves neither the revision nor the config, so these fold rows
            # would be cached until the next desk event: serve the log's open set now (open_set reads it once an error is named).
            rows = desk.desk_rows(*desk.open_set(self.store))
        return rows

    def _named(self):
        with self.store.lock:
            return "desk_fold" in self.store.errors
