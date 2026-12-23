"""Which folds the room's Store feeds itself, and which events it then lets go of (orch#99 / G17).

The daemon held every event it ever logged, about 4 KB each. The eight plumbing kinds below were half the log, and a Codex
chair's own output (its `item` and `turn` events) was most of the rest that nobody reads as mail. Their readers are all folds
over a whole history, so each fold is registered with the Store (Store.register_fold) BEFORE the replay: every upsert, replay
included, feeds it, and from then on the Store may drop an old event's dict (down to CAP hot per kind, plus each author's
newest: Store._witnesses) without any reader losing it. The dict comes back from SQLite by rowid when something asks for
that exact event.

Not here: any kind whose readers still walk their bucket. A kind joins `PLAN` only after every reader of it is a registered
fold or a SQLite read. `Store.bucket` and `since_key` refuse a key that has evicted anything, so a reader missed here fails
loud on its first call instead of answering short.

MAIL (orch#99 S2b): plain mail (Store._evictable's third shape) is trimmed to MAIL_CAP of its evictable rows. Its readers use
the registered mail fold (projections._Mail, mail_where's cold read) or a cold-safe walk (pager). A migration's carry reads
mail from the hot set, so the mail trim pauses while any migration is open, by migration id across chairs, from before the
replay (`_open_migrations` reads the log first, so the replay cannot evict what an open carry later needs); migrate.start
refuses outright once mail has been evicted.
"""
from . import batches, deskfold, ledger, projections, receipts, steward
from .store import MAIL

MANIFEST_CAP = 50       # hot handoff manifests (~55 KB each: a phase snapshot); the readers pick by the fold and read an old one from SQLite
CAP = 500               # hot events kept per plumbing kind
HYSTERESIS = 500        # a kind is trimmed back to CAP only after it passes CAP + HYSTERESIS
MAIL_CAP = 1000         # evictable mail rows kept hot (asks, answers, the owner's words and the rest are kept besides)
MAIL_HYSTERESIS = 500
MIGRATION_EVENTS = ("migration_started", "carry_over_consumed", "migration_aborted")
REPLAY_HOLD = "replay"

# (fold name, meta.event, state class). The names are the ones the readers already ask for (projections.fold, batches._fold).
PLAN = (("delivered", "delivered", projections._Delivered),
        ("woke", "woke", projections._Woken),
        ("inject", "inject", projections._Injects),
        ("inject_done", "inject_done", projections._InjectDone),
        ("batches.batch", "batch", batches._Batches),
        ("batches.batch_acked", "batch_acked", batches._Closed),
        ("batches.batch_sent", "batch_sent", batches._Sent),
        ("batches.item", "item", batches._Items),           # a Codex chair's own output (store.own_output)
        ("batches.turn", "turn", batches._Completed),
        ("notes", ledger.EVENT, ledger._Notes),             # P55-3 rank 3: a note's text is read back for the rows shown
        ("booted", "booted", projections._Booted))          # P55-3 rank 8: the newest ack's docs are read back by id
# meta.event kinds that no reader walks (approve.py writes them; the overrule reads approvals from SQLite): capped, no fold.
CAPPED = ("approval", "ran", "ignition", "wake_held", "mediated", "claude_turn", "tool_time", "steward_read",   # G98: ignition, wake_held and mediated are write-only system rows (no bucket reader); P54-3c: claude_turn too, the tracker reads SQLite; P54-19: tool_time too; P55-3 rank 5: steward_read, which no reader asks for by name
          "approval_pending",   # P55-3 rank 8: a permission call's record is its approval_calls row, so nothing reads this event's dict back by name
          "phase_rule")         # P55-3 rank 9: phases.py reads SQL, and ledger._cleared reads the log's event-name index
# meta.event kinds that are also mail (a chair's say, filed under MAIL and its own key): capped with no fold, and evicted
# from both buckets (Store.cap paired). final_response's one reader, handoff_status.evidence, reads SQLite (G98).
CAPPED_MAIL = ("final_response",)


class _Migrations(projections.Eager):
    """The open migrations: every `migration_started` id with no `carry_over_consumed` or `migration_aborted` of its own."""

    def __init__(self):
        self.open = set()

    def prepare(self, e):
        m = projections.meta_of(e)
        mid, started = m.get("migration_id"), m.get("event") == "migration_started"
        hash(mid)

        def apply():
            if mid is not None:
                (self.open.add if started else self.open.discard)(mid)
        return apply


def _open_migrations(log):
    """The migration ids the log leaves open, read before the replay (Log.by_kind: the meta.event index)."""
    started = {(e.get("meta") or {}).get("migration_id") for e in log.by_kind("migration_started")}
    ended = {(e.get("meta") or {}).get("migration_id") for event in MIGRATION_EVENTS[1:] for e in log.by_kind(event)}
    return started - ended - {None}


def register(store, log):
    """Wire `store` before db.replay(log, store): its cold reader, every fold in PLAN, the CAPPED kinds, the usage receipts'
    memory, and the mail (its fold, its cap, and the migration hold). `usage_receipt` events stay in memory in a steward room,
    whose token fold (receipts.room_tokens) still walks them."""
    store.cold = log
    for name, event, make in PLAN:
        store.register_fold(name, ("event", event), make, cap=CAP, hysteresis=HYSTERESIS)
    for event in CAPPED:
        store.cap(("event", event), CAP, HYSTERESIS)
    for event in CAPPED_MAIL:
        store.cap(("event", event), CAP, HYSTERESIS, paired=True)
    store.register_fold("manifests", ("event", ledger.MANIFEST), ledger._Manifests, cap=MANIFEST_CAP, hysteresis=MANIFEST_CAP)
    store.register_fold("receipts", ("event", receipts.EVENT), receipts.Keys,
                        cap=None if steward.is_steward_room() else CAP, hysteresis=HYSTERESIS)
    migrations = _Migrations()
    for event in MIGRATION_EVENTS:
        store.register_fold("migrations." + event, ("event", event), lambda _store: migrations)
    store.hold_while(MAIL, lambda: bool(migrations.open))
    if _open_migrations(log):
        store.hold_eviction(MAIL, REPLAY_HOLD)
    store.register_fold("mail", MAIL, projections._Mail, cap=MAIL_CAP, hysteresis=MAIL_HYSTERESIS)
    store.register_fold("desk", ("desk",), deskfold.DeskFold)          # P55-8 1b.1: uncapped, nothing evicts a desk row yet


def settle(store):
    """After db.replay: the replay's mail hold lifts (an open migration still holds the trim through its own fold)."""
    store.release_eviction(MAIL, REPLAY_HOLD)
