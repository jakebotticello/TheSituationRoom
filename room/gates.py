"""The board and Desk passes' change gates (R2, outside review 03 §R2, REV room:163019).

Each pass used to fold the whole log every few seconds and publish the result. A gate folds only when what its output reads
has changed, and the store publishes only a changed output (store.set_board, store.set_desk):

    BoardGate(store).run(roster, problems)    folds when the board events, the live-chair set or the problems moved
    DeskGate(store).run()                     re-folds when a room ask or answer or the live config moved; every pass refreshes the ages

The change keys are read BEFORE the events, so an upsert landing in between only costs one extra fold next pass.
"""
from . import board, desk, roomconfig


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
    def __init__(self, store):
        self.store, self._rev, self._cfg, self._rows, self._diags = store, None, None, None, []

    def run(self):
        """-> whether it re-folded. The cached rows carry the ages of the fold; each pass hands the store NEW rows with the
        age as of now, and the store publishes only when another field changed. Who an ask was addressed to is read from the
        live config (desk.closes), which seatreg re-freezes in place, so a new snapshot re-folds too."""
        rev, cfg = self.store.key_revision(("desk",)), roomconfig.current()
        folded = rev != self._rev or cfg is not self._cfg or self._rows is None
        if folded:
            self._rows, self._diags = desk.build_desk(self.store.bucket(("desk",)))
            self._rev, self._cfg = rev, cfg
        self.store.set_desk([dict(row, age_s=desk._age_s(row["written_at"])) for row in self._rows])
        self.store.set_error("desk", "; ".join(self._diags) if self._diags else None)
        return folded
