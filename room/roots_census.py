"""G79 roots consumer, Phase A: one verdict per REGISTERED room on whether its daemon's own reported roots agree with the registry.

    census(entries, rows, answers) -> {"total": M, "match": N, "unknown": M - N, "rooms": [{"id", "verdict", "why"}, ...]}

Pure and inert: it reads nothing, calls nothing and nothing calls it yet (Phase B is the Steward-gated caller). `entries` is the
registry (id -> row), `rows` the Steward's room rows (steward_link.room_rows: state, linked, boot_id, code_ref), `answers` each room's
parsed GET /api/steward/state answer ({"data": {"roots": ...}}) or None. Every registered room gets a verdict, so a room left out of
`rows` or `answers` reads UNKNOWN and is counted: an all-MATCH total can never hide an omission. MATCH needs the room up and linked, an
answer on the SAME boot and code_ref the room row reports, and steward_export.roots_check agreeing on the id, boot, code_ref and ALL of
home, chairs and state. Anything else is UNKNOWN with a named cause. A `why` never echoes a path, ref or boot value.

Bound: the paths compare as configured text. A junction or alias is not resolved, so MATCH is not proof of the physical folder, and
this is not a census of processes or a clearance of any unit or move.
"""
from . import steward_export

MATCH, UNKNOWN = "MATCH", "UNKNOWN"


def judge(entry, row, answer):
    """-> (verdict, why) for one registered room."""
    if not isinstance(row, dict):
        return UNKNOWN, "the room has no Steward row"
    if row.get("state") != "up":
        return UNKNOWN, "the room is not up"
    if row.get("linked") is not True:
        return UNKNOWN, "the room is not linked"
    if not isinstance(answer, dict) or not isinstance(answer.get("data"), dict):
        return UNKNOWN, "no state answer"
    ok, why = steward_export.roots_check(answer["data"].get("roots"), entry, row.get("boot_id"), row.get("code_ref"))
    return (MATCH, "") if ok else (UNKNOWN, why)


def census(entries, rows, answers):
    """One verdict for every room in `entries`, with the N of M count. A room whose judgement raises is UNKNOWN, never skipped."""
    by_id = {row.get("id"): row for row in rows if isinstance(row, dict)}
    out = []
    for room_id in sorted(entries):
        try:
            verdict, why = judge(entries[room_id], by_id.get(room_id), (answers or {}).get(room_id))
        except Exception as exc:                       # noqa: BLE001: a room that cannot be judged is UNKNOWN, named, and counted
            verdict, why = UNKNOWN, f"the verdict failed ({type(exc).__name__})"
        out.append({"id": room_id, "verdict": verdict, "why": why})
    match = sum(1 for r in out if r["verdict"] == MATCH)
    return {"total": len(out), "match": match, "unknown": len(out) - match, "rooms": out}
