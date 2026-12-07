"""P45-10 (orch#340): the Projects Stop drains a room's seats BEFORE it kills the room's listener. A daemon killed over a live seat
leaves that seat's shim and claude running (a project room, OC g44: the six-check proof refused).

While the target daemon still answers, each occupied seat is stopped through the TARGET's own guarded lifecycle (the Steward link's
`seat_op`: exact generation, handoff-protected, one receipt per action; the bearer goes out only after the port proves it is that
room). Every non-OC seat goes first, OC last. A `stopping` echo is acceptance, not proof: a seat counts as gone only when the room's
own seat list (`state`, GET) no longer shows that generation occupied. A seat that refuses, or does not clear in time, is named, and
the caller then leaves the listener UP: a stopped listener over a live seat is the orphaning this exists to prevent. No pid or name
matching anywhere. Named residual, deferred (orch 959299): a spawn that begins after the final read is not seen; the six-check proof
that follows the listener stop names a stranded process, and a retried Stop drains again."""
import secrets
import time

from . import steward_link

PER_SEAT_S, TOTAL_S, POLL_S = 60, 180, 1.0


class DrainRefused(Exception):
    """The drain could not prove every seat gone. `str()` is the plain-language 409 text the owner sees."""


def _say_unreadable(room_id, why):
    return DrainRefused(f"Stop could not finish: room {room_id}'s seat list could not be read ({why}). The room was left running. "
                        "Press Stop again once the room answers.")


def _read(room_id, call):
    """-> the room's seating rows. The room's `state` answer is {"receipt": {...}, "data": {"seating": [rows]}} (server._steward_export).
    Anything else, or any row that is not a seat row, is DrainRefused: an unreadable list is never an empty one."""
    try:
        status, answer, _ = call(room_id, "state")
    except steward_link.StewardLinkError as exc:
        raise _say_unreadable(room_id, f"{exc.kind}: {exc}") from None
    data = answer.get("data") if isinstance(answer, dict) else None
    rows = data.get("seating") if isinstance(data, dict) else None
    if status != 200 or not isinstance(rows, list):
        raise _say_unreadable(room_id, f"it answered {status} without a seat list")
    if not all(isinstance(r, dict) and isinstance(r.get("chair"), str) and isinstance(r.get("state"), str) for r in rows):
        raise _say_unreadable(room_id, "a seat row was malformed")
    return rows


def _occupied(rows):
    return {r.get("chair"): r for r in rows if r.get("state") != "vacant" and r.get("chair")}


def _is_oc(row):
    return "OC" in (row.get("roles") or ())


def _wait_gone(room_id, chair, generation, call, sleep, clock, deadline):
    """Poll the room's own seat list until `chair` no longer shows this generation occupied. -> None when proved, else why not."""
    while True:
        try:
            row = _occupied(_read(room_id, call)).get(chair)
        except DrainRefused:
            return "the room stopped answering before the seat's exit could be confirmed"
        if row is None or row.get("generation") != generation:
            return None
        if clock() >= deadline:
            return "it was still running when the wait ended"
        sleep(POLL_S)


def _stop_one(room_id, row, call, sleep, clock, deadline):
    """-> None when the seat is proved gone, else a short plain reason."""
    chair, generation = row["chair"], row.get("generation")
    if type(generation) is not int:
        return "it has no recorded generation to stop"
    if row.get("state") != "stopping":                    # a stop already claimed is waited on, not asked twice
        receipt = secrets.token_hex(16)
        try:
            status, answer, _ = call(room_id, "seat_op", {"seat": chair, "op": "stop", "generation": generation, "force": True},
                                     receipt_id=receipt)
        except steward_link.StewardLinkError as exc:
            return f"the stop request failed ({exc.kind})"
        if status != 200 or not isinstance(answer, dict):
            # a refusal is the room's JSON {"error": "refused", "detail": <reason>} (server._error); `error` only if there is no detail
            said = [answer.get(k) for k in ("detail", "error")] if isinstance(answer, dict) else []
            detail = next((s for s in said if isinstance(s, str) and s), "no reason given")
            return f"the room refused to stop it ({detail[:160]})"
        if answer.get("outcome") != "stopping" or (answer.get("receipt") or {}).get("id") != receipt:
            return "the room's answer did not confirm the stop request"
    return _wait_gone(room_id, chair, generation, call, sleep, clock, deadline)


def _drain(room_id, call, sleep, clock, per_seat_s, total_s, gone):
    """-> {chair: why} for every seat not proved gone; `gone` collects the chairs that were."""
    began = clock()
    stuck = {}
    for group_is_oc in (False, True):
        rows = _read(room_id, call)                      # re-read between the groups: a seat started meanwhile joins
        todo = [r for r in _occupied(rows).values() if _is_oc(r) is group_is_oc]
        if group_is_oc and stuck:
            stuck.update({r["chair"]: "left running because other seats are still up; OC is always stopped last" for r in todo})
            break
        for row in sorted(todo, key=lambda r: r["chair"]):
            if clock() - began >= total_s:
                stuck[row["chair"]] = "not reached before the time limit"
                continue
            why = _stop_one(room_id, row, call, sleep, clock, min(clock() + per_seat_s, began + total_s))
            if why is None:
                gone.append(row["chair"])
            else:
                stuck[row["chair"]] = why
    if not stuck:                                        # the last read: nothing may be left standing
        stuck.update({chair: "it was still occupied on the final check" for chair in _occupied(_read(room_id, call))})
    return stuck


def drain(room_id, call=steward_link.call, sleep=time.sleep, clock=time.monotonic, per_seat_s=PER_SEAT_S, total_s=TOTAL_S):
    """Stop every occupied seat of the registered room `room_id`, OC last. -> the chairs proved gone, in the order stopped. Raises
    DrainRefused (plain text, naming each seat that is still running and why) when any seat was refused, timed out or could not be
    confirmed, or when the seat list could not be read; the room's listener must then be left alone.
    TIME: `per_seat_s` and `total_s` bound the WAITING for a seat's exit, and `total_s` also decides whether the next seat is asked at
    all (a seat not reached is named). One link call keeps its own transport budget (steward_link: seat_op 120 s), so the wall clock
    can pass `total_s` by at most that one call."""
    gone = []
    try:
        stuck = _drain(room_id, call, sleep, clock, per_seat_s, total_s, gone)
    except DrainRefused as exc:                          # a read failed after earlier seats may already have stopped: say so
        raise DrainRefused(f"{exc} Seats already stopped before that: {', '.join(gone)}." if gone else str(exc)) from None
    if stuck:
        names = "; ".join(f"{chair}: {why}" for chair, why in sorted(stuck.items()))
        raise DrainRefused(f"Stop did not shut room {room_id} down. These seats are still running: {names}. The room itself was left "
                           "running, so nothing is orphaned. Pressing Stop again retries: it asks the remaining seats to stop "
                           "first (OC last), then stops the room.")
    return gone
