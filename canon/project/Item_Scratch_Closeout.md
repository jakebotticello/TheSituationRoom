# Item scratch and closeout

Every item works in its own scratch folder and closes it out the same way. This file is the one checklist; manual entries point
here and do not repeat the steps. the owner via Archi 1694549 and 1695109; orch rulings room:1702533 (room.log), 1702790, 1702799;
revw 1702767, 1702771.

## Where a chair works

`<active checkout>/_scratch/<chair>/<item>/`, named for the item's ledger id (`_scratch/engi3/P57-7/`). The active checkout is
the worktree the item builds in, or main for an item with no worktree. Scratch that belongs to no item goes in
`_scratch/<chair>/misc/`; closeout never touches it.

Name new files `<item>_<purpose>.<ext>` (`P57-7_inventory.md`). The purpose says what the file is for; the item prefix is what
shows the item on the Desk's delete card.

## Closing an item out (in this order, before the Desk reaps the worktree)

1. **Dependency check.** `python tools/scratch_deps.py _scratch/<chair>/<item>`. A file named by tracked source (REFERENCED) or
   cited by a tracked document (CITED) is not disposable. Migrate it to its tracked home in the same change as the file that
   names it (tests to `room/tests` or `web/tests`, helpers to `tools/`, recorded captures to `room/tests/fixtures/<area>/`, a
   design contract to `canon/build-specs/` by OC), or flag it kept. The tool finds literal names only: an unreferenced file is
   a hint for the owner's call, never permission to trash it.
2. **Keep list.** Name what stays as evidence (files a ledger item or a note cites, receipts, final screenshots), one line of
   why for each.
3. **Classify.** `python tools/scratch_deps.py _scratch/<chair>/<item> --closeout --keep a,b` prints PROTECTED, KEPT, REFERENCED
   and DISPOSABLE and the exact `trash source=` lines. It moves nothing. A referenced child keeps its top-level directory unless
   the directory is split first.
4. **Trash.** Each DISPOSABLE entry goes with `trash source=<exact path>`, one path per call. When every entry is disposable the
   whole folder goes as one entry, and its leaf is the item. A chair without the Delete tick sends the Desk the exact list
   instead.
5. **One request.** One `trash op=request names=[...]` for every entry from step 4; a Delete-ticked Desk files `op=empty`
   (`Delete_Broker_SOP.md`). The card lists names and sizes; the item prefix is how the owner sees whose they are.
6. **Record on the ledger item, one note:** kept paths with why, trash entry names, the request id, and the approval state
   (`pending`, `approved: deleted N of M`, `denied`). A pending approval does not hold the item open.

## Never disposable

The tool protects these by name: `_scratch/wt/`, `_scratch/qc/`, `_scratch/chairs/`, `_scratch/handoff/`, `_scratch/desk/`,
`_scratch/push-bundles/`, `_scratch/room.log`, any `misc/` folder, a link or junction, and anything named `.git`. The trash tool
refuses links and junctions, `.git`, room secrets and another chair's worktree on its own.

## Not covered

The flat scratch left from before this rule (`_scratch/<chair>/*` with no item folder) is a one-time cleanup through the same
broker, as its own request.

---

*Last updated: 12-19-26 · HARNESS_tsar orch g428 · orch · authored from engi3's draft 1704110 (P57-7/P57-8); protected list matches scratch_deps.PROTECTED · Footer rule: one line only, date · session · author · one-line summary.*
