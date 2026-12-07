"""P46-12 Phase 1 (orch 1005727, revw PLAN YES 1009309): discard a stuck or failed create.

    discard(store, create_id, deps) -> the receipt as the page reads it
    load_receipt(store, create_id)  -> the receipt, or None

It unwinds only what this create is PROVEN to have made, and only on an INACTIVE room: the registry row, tasks, Steward link and both
credential copies, through unregister_core (no second revoke, and no stop: a live room is refused by name). It never touches the canon
group, a GitHub repo or a pushed commit; those are named in the receipt for the owner. The project folder is Phase 2 (below, P46-18).

Order, all under the create's own lock (Flow.advance and the watch take the same lock, so they stay fenced through it):
    1 eligibility, read-only    2 the receipt, state "pending"    3 record["discarding"] set, watch cancelled
    4 unregister_core           5 the receipt's final state       6 the live record dropped
A receipt that will not write sets nothing; a flag that will not save removes the pending receipt; an unregister_core refusal is
"pre-effect" only when a re-read shows the row present and the Steward link state unchanged (it revokes the link BEFORE the registry row
goes, so a later refusal may follow a real effect). Anything else keeps the flag and the receipt, marked `blocked`, and a repeat call
finishes: row still there, stamp ok -> unregister_core again (Links.revoke is idempotent); row gone and the retained home still stamped
with this create_id -> `interrupted`, and the receipt's repeat then confirms the cleanup unregister would have done (deps.confirm, a gone room's
tasks, credential and link; all clean -> `done`, else `partial`, else it stays `interrupted`); row gone, no stamp -> refused by name.

Receipt states: pending | blocked | done | partial | interrupted. `done` only when the tasks, credential and link all came back clean;
a residual (an orphan task, an unrevoked credential, a partly revoked link) is `partial` and named with its owner and next step. The
receipt outlives the record: the status route serves it ("discarded", "discarded_partial", "discarded_interrupted").

P46-6 home step (orch 1028161/1028381, revw 1028352): a clean (`done`) discard also clears a NEVER-BOOTED retained home, so "failed create, Discard,
create again" works. It removes roster_seed.json, then wt_root.json (the worktrees marker, when the room has one), then create.json (the stamp, last), only when the home lists as just those and room.log, each an
ordinary file, the stamp is this create's, the registry reads and no row holds the home; each unlink re-proves that. state\\, chairs\\ or anything
else is left untouched and named. room.log stays (registry._retired_reuse accepts it). The result is receipt["home"] {outcome, removed, reason}.

P46-18 (owner D4): the PROJECT FOLDER is no longer only named. A final receipt's folder step moves it into the Steward's trash/ through the trash
broker (trash.move_created) and files ONE delete request for that entry on the Steward's broker (Deletes.file); the owner's answer on that request is
the only permanent delete. It moves only a folder this create is proved to have built NEW (scaffold new), that this discard finished clean
("done"), that never pushed (state and echo prove it, since an old receipt keeps no `applied`), and whose own canon/BOOT.md carries this
create_id (the broker reads that itself). Any other folder is refused by name, untouched, and the receipt says why. A request, once filed, is
final for the folder in whatever state it ends: a repeat Discard never files a second one. A move that succeeded but whose request did not
file says so, and a repeat files it.

P46-20 (orch#371, owner D1): retire(store, create_id, deps) is the same folder step for a GREEN create whose room is already unregistered (the unregister
routes call it, and so does Discard on a green record whose row is gone, which is how an already-unregistered room is cleared). It proves, all
four: the row is absent (the registry reads), the registry step's recorded room (id, project_dir) is this create's record, the retained home
carries this create's stamp, and deps.confirm's cleanup of the gone room's tasks, credential and link comes back. Then it writes a `retired`
receipt (done, or partial with residuals) and runs the folder step, which for a retired receipt does not ask whether the create pushed (the
delete request is the owner's one answer); built-new, the clean state and the broker's own proof stand. A folder already absent is `gone`, clean, and
final like `trashed`. Every folder move, a normal Discard's too, first reads the registry fresh: a registered room on the same project folder (another
arc may share it) refuses the move by name.
A retired receipt never runs the clearing home step: the stamp stays the proof of the home. Instead (P46-20 B) a clean one asks the owner, once, to delete the
retired room home in place (deps.home_request, the broker's file_home_once; receipt["home_delete"]); a refusal is named and a repeat tries again.
P46-24: a normal clean Discard whose clearing step KEPT the home (a booted room's state\\ and chairs\\) asks the same way; a partial or interrupted one asks nothing. The normal Discard's never-pushed gate is unchanged.
"""
import os
import re
import time

from . import create_flow, create_steps, jsonstore, push_step, registry, roster_seed, worktrees
from .create_flow import StepError
from .trust_step import built_new

FOLDER = "discarded"
SETUP_FILES = (roster_seed.SEED_FILE, worktrees.SIBLING_MARKER, create_steps.STAMP)      # what the registry step writes into a room home before anything boots (P46-7 added the worktrees marker); cleared in this order, the stamp (ownership proof) last
HOME_FILES = frozenset((*SETUP_FILES, "room.log"))              # the whole of a never-booted retired home; registry._retired_reuse already reuses it once only room.log is left
FINAL = ("done", "partial", "interrupted")
OWNER = "Stew or the Desk"
NO_PUSH = (None, "pending", "skipped")      # the push step's states that prove it never ran
GONE = "the registry row is gone"           # the `undone` room word of a room that left the registry before this Discard ran
KEPT_FOLDER = re.compile(r"^project folder (.+?) \(holds \.git; (?:Jake|the owner) removes it\)")      # _kept's first line, the path of a Phase 1 receipt


class Deps:
    """What a discard needs from the switchboard, injected so this module imports none of it.
    unregister(room_id) -> unregister_core's answer, raising `refusal`; status(room_id) -> room_tasks.status; idle: the task states that mean
    nothing can start the room; links: an object whose state(room_id) reads the Steward link; clock: time.time. The folder step's two:
    trash(project_dir, create_id) -> {entry} (trash.move_created, bound to the Steward's trash) and request(entry) -> {id, ask} (the Steward
    broker's Deletes.file for that one entry); either may be None, and the folder step then says so. confirm(row) -> unregister_core's answer
    shape for a room already gone from the registry (row: id, port, room_home, project_dir); None leaves such a receipt `interrupted`.
    home_request(home, create_id) -> {id, ask} (the Steward broker's Deletes.file_home_once); None, and a retired receipt's home step says so."""

    def __init__(self, unregister, refusal, status, idle, links, clock=time.time, trash=None, request=None, confirm=None, home_request=None):
        self.unregister, self.refusal, self.status, self.idle, self.links, self.clock = unregister, refusal, status, idle, links, clock
        self.trash, self.request, self.confirm, self.home_request = trash, request, confirm, home_request


def receipt_path(store, create_id):
    return store.path(create_id).parent / FOLDER / f"{create_id}.json"


def load_receipt(store, create_id):
    try:
        data = jsonstore.load(receipt_path(store, create_id))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("create_id") == create_id else None


def _write(store, receipt):
    jsonstore.write_atomic(receipt_path(store, receipt["create_id"]), receipt)


def view(receipt):
    """The receipt as the page reads it after the live record is gone."""
    state = receipt["state"]
    outcome = "discarded" if state == "done" else f"discarded_{state}" if state in FINAL else "discarding"
    return {"create_id": receipt["create_id"], "room_id": receipt.get("room_id"), "outcome": outcome, "state": state,
            "residuals": receipt.get("residuals", []), "kept": receipt.get("kept", []), "blocked": receipt.get("blocked"),
            "undone": receipt.get("undone"), **({"retired": True} if receipt.get("retired") else {}), **({"home": receipt["home"]} if receipt.get("home") else {}),
            **({"home_delete": receipt["home_delete"]} if receipt.get("home_delete") else {}),
            **({"folder": receipt["folder"]} if receipt.get("folder") else {})}


def _step(record, name):
    return next((s for s in record["steps"] if s["step"] == name), None) or {}


def _room_for(record, create_id):
    """The room id this create is PROVEN to have registered: the record's own, or a row that carries this create's stamp when the registry
    step's intent was saved and its outcome was not (a crash between registry.create and the record's write). None when there is none.
    A row on this create's folder that does NOT carry its stamp (or two of them) is ambiguous: refused by name, never skipped, so a
    half-made registration is not left behind and a foreign room is not unregistered."""
    if record["room_id"]:
        return record["room_id"]
    step = _step(record, "registry")
    if not step.get("intent"):
        return None
    ctx = create_flow.Ctx(record)
    body = create_steps.STEPS["registry"]
    observed = body.readback(ctx, step["intent"])
    if not observed["rows"]:
        return None
    if body.provenance(ctx, step["intent"], observed) != "ours":
        raise StepError(409, "a registry row on this create's folder is not provably this create's (no matching create stamp, or more than one "
                             "row), so Discard leaves it alone and changes nothing; Stew or the Desk checks who owns it")
    return observed["rows"][0]["id"]


def _nothing_sent(push):
    """True only for the push step at the owner's J1 wait (the owner has no enrolled credential) on its FIRST run: waiting on that prompt, attempt 1, no recorded
    attempt, and a last outcome that is none or the broker's no-credential refusal. Every J1 path on a first run sends nothing (the head read is refused, or
    the broker refuses before it queues an ask), and attempt 1 means no earlier run could have submitted. A later J1 cannot show that (create_flow clears
    `applied` on a Resume), so it is not proved and keeps the push refusal and the kept folder."""
    echo = push.get("echo") or {}
    return (push.get("state") == "waiting" and push.get("prompt") == push_step.J1 and push.get("attempt") == 1 and push.get("applied") is None
            and echo.get("outcome") in (None, push_step.NO_CREDENTIAL))


EXISTING_FOLDER = "(an existing project, kept as it was; nothing here deletes or moves it)"


def _existing(record):
    """True when the folder was a repo already there, not one this create made: the scaffold adopted it (mode adopt or fill), or the git step kept
    history that was not this create's. A scaffold or git record that says neither keeps the text that tells the owner to remove the folder."""
    scaffold = _step(record, "scaffold")
    mode = (scaffold.get("applied") or scaffold.get("echo") or {}).get("mode")
    return mode in ("adopt", "fill") or ((_step(record, "git").get("echo") or {}).get("root_commit") or {}).get("action") == "kept-existing"


def _kept(record, room):
    """What a Phase 1 discard leaves and names, one phrase each (never undone). `room` is the receipt's room, None when no row was made."""
    scaffold, remote, push, guest = (_step(record, name) for name in ("scaffold", "remote", "push", "guest"))
    form, made = record["form"], scaffold.get("applied") or scaffold.get("echo") or {}
    kept = [f"project folder {form.get('project_dir')} " + (EXISTING_FOLDER if _existing(record) else "(holds .git; the owner removes it)")]
    if room:
        kept.append(f"room home {room['room_home']} (retired, its files kept; it may block a later create on this folder, and Stew or the Desk reviews it under the normal approvals)")
    if made.get("group"):
        kept.append(f"canon group {made['group']!r} ({made.get('canon_group', 'unknown')})")
    if form.get("owner") and form.get("repo") and remote.get("state") in ("done", "kept"):
        kept.append(f"GitHub repo {form['owner']}/{form['repo']} (it already existed with its history; this create did not create or change it, and it is not to be deleted)"
                    if (remote.get("echo") or {}).get("action") == "established"
                    else f"GitHub repo {form['owner']}/{form['repo']} (this flow never deletes one; delete it on GitHub yourself)")
    tip = (push.get("intent") or {}).get("tip") or (push.get("echo") or {}).get("tip")
    if tip and not _nothing_sent(push):      # a J1 wait pushed nothing: the tip is a local commit
        kept.append(f"pushed commit {tip}")
    if guest.get("state") in ("done", "kept") and form.get("guest"):
        kept.append(f"guest {form['guest']!r} in the discarded room's home")
    return kept


def _refuse_if_unsafe(record):
    """The effects that must settle first (plan rule 2): a push or repo create that may be in flight is never raced. A first-run J1 wait is the one
    prompt that is not in flight (_nothing_sent: nothing was sent), so it may be discarded."""
    push, remote = _step(record, "push"), _step(record, "remote")
    if push and not _nothing_sent(push) and (push["state"] == "running" or (push["state"] == "waiting" and push["prompt"])
                 or (push["applied"] is not None and push["state"] not in create_flow.FINAL)):
        raise StepError(409, f"the push step is {push['state']}" + (f" on a prompt ({push['prompt']})" if push.get("prompt") else "")
                        + ("; a push attempt is recorded and its result is not final" if push["applied"] is not None else "")
                        + "; answer the prompt or Resume to settle it before discarding")
    if remote and (remote["state"] == "running" or (remote["applied"] or {}).get("created") == "unknown"):
        raise StepError(409, "the GitHub repo create may have happened and is unproved; Resume to read it back before discarding")


def _inactive(deps, room_id):
    """unregister_core's own proof, read first so a live room is refused before anything is written."""
    try:
        state = deps.status(room_id)
    except Exception as exc:                        # noqa: BLE001 - an unread room is not proved down
        raise StepError(409, f"room {room_id} is not provably down ({type(exc).__name__}); stop it and try again") from None
    if state.get("up") is not False or state.get("occupied") is not False or state.get("error") or state.get("task_state") not in deps.idle:
        raise StepError(409, f"room {room_id} is up or not provably down (up={state.get('up')!r}, occupied={state.get('occupied')!r}, "
                             f"task {state.get('task_state')!r}); stop the room first, then discard")


def _link(deps, room_id):
    try:
        return deps.links.state(room_id)
    except Exception as exc:                        # noqa: BLE001 - an unreadable link can never prove "no effect"
        return {"unreadable": type(exc).__name__}


def _row(room_id, strict=True):
    """The room's registry row, or None when it has none. An unreadable registry is a named 503 (never "gone"); with strict False it reads
    None, for the readback after a refusal, where "present" is the only reading that proves anything."""
    try:
        return registry.load().get(room_id)
    except registry.RegistryError as exc:
        if strict:
            raise StepError(503, f"the room registry will not read: {exc}") from None
        return None


def _stamped(room_home, create_id):
    return create_steps.read_stamp(room_home) == create_id


def _residuals(answer, room_id, home):
    """[{what, owner, next}] for every part of unregister_core's answer that did not come back clean."""
    out, tasks = [], answer.get("tasks") or {}
    for kind in ("run", "helper"):
        said = str(tasks.get(kind, ""))
        if not said.startswith(("removed", "absent")):
            out.append({"what": f"the room's {kind} task: {said}", "owner": OWNER,
                        "next": f"it was left installed on purpose; check its owner and action, then resolve it through the approved tools (room {room_id})"
                                if said.startswith("kept") else
                                f"remove it with room_tasks.remove_tasks on the removed row (id {room_id}); it may keep running"})
    if str(answer.get("credential", "")).startswith("NOT revoked"):
        out.append({"what": f"credential: {answer['credential']}", "owner": "Stew", "next": f"revoke both copies: creds.revoke_room({room_id!r}, <room home>)"})
    link = answer.get("steward_link")
    if link and link.get("state") != "revoked":
        out.append({"what": f"Steward link {link.get('state')}, left {link.get('left')}", "owner": "Stew", "next": "clear the named link files"})
    return out


def _says(exc):
    return getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"


def _no_push(push):
    """True only when the push step provably never ran: absent, pending or skipped, with no echo, tip or recorded attempt. An old receipt keeps no
    `applied`, so for it the state and the echo are the whole proof, and failed, done, kept, running, waiting or unknown count as pushed. The one other
    proof is the receipt's frozen `nothing_sent` (_nothing_sent, read from the live record at the first Discard): a first-run J1 wait pushed nothing."""
    return push.get("nothing_sent") is True or (push.get("state") in NO_PUSH and not (push.get("echo") or push.get("tip") or push.get("applied")))


def _folder_refusal(receipt, deps):
    """Why this receipt's project folder may not be moved, or None: the receipt's own facts, then a fresh read that no registered room holds the
    folder (the caller's half of the proof; the broker proves the folder's own stamp, root and contents)."""
    if receipt["state"] != "done":
        return f"the discard ended {receipt['state']}, not clean: a task, credential or link may still use the folder"
    if not receipt.get("built_new", (receipt.get("scaffold") or {}).get("mode") == "new"):
        return "this create did not build the folder new (an existing repo, or a scaffold it did not finish)"
    if not receipt.get("retired") and not _no_push(receipt.get("push") or {}):
        return "cannot prove no push: the push step is not absent, pending or skipped, or it left an echo or tip"
    if not receipt.get("project_dir"):
        return "the receipt names no project folder"
    return _claimed(receipt["project_dir"])


def _claimed(project):
    """Why a registered room blocks moving `project` right now, else None. Read fresh before every move: the registry allows another arc on the same
    project folder, so a later Create may have adopted this folder (scaffold keeps its old BOOT stamp) and a retry must never move a live room's."""
    try:
        for row in registry.load().values():
            if registry.same_path(row["project_dir"], project):
                return f"room {row['id']} is registered on this project folder"
    except registry.RegistryError as exc:
        return f"the room registry will not read ({exc}), so no registered room can be ruled out"
    return None


def _absent(path):
    """True only when `path` is provably not there: its parent lists as a folder and an lstat of it says FileNotFoundError. Any other failure, and a
    parent that is itself missing (an unplugged drive), is no proof."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return os.path.isdir(os.path.dirname(os.path.normpath(path)))
    except OSError:
        return False
    return False


def _home_blocker(home, create_id):
    """-> (reason, present): why `home` may not be cleared right now, else None, and which setup files it holds. Read fresh each time. The home must
    list as only HOME_FILES, each an ordinary file (no link, no folder: state\\ and chairs\\ stay, named). With either setup file present the
    stamp must be this create's, the registry must read, and no row may hold the home. With neither present there is nothing to clear, and
    nothing here proves anything about the home."""
    try:
        with os.scandir(home) as found:
            entries = list(found)
    except FileNotFoundError:
        return None, []
    except OSError as exc:
        return f"its home cannot be listed ({type(exc).__name__})", []
    extra = sorted(entry.name for entry in entries if entry.name.lower() not in HOME_FILES or not entry.is_file(follow_symlinks=False))
    if extra:
        return f"it holds {', '.join(extra)}, beyond the never-booted setup files", []
    present = [name for name in SETUP_FILES if any(entry.name.lower() == name for entry in entries)]
    if not present:
        return None, []
    if create_steps.read_stamp(home) != create_id:
        return "its create stamp is not this create's, so the files are not provably its own", present
    try:
        rows = list(registry.load().values())
    except registry.RegistryError as exc:
        return f"the registry will not read ({exc})", present
    if any(registry.same_path(row["room_home"], home) for row in rows):
        return "a registered room holds this home", present
    return None, present


def _clear_home(home, create_id):
    """Remove a NEVER-BOOTED retired home's setup files, seed first and the stamp last, re-proving _home_blocker just before each unlink; a crash
    between the two leaves the stamp, so a repeat proves ownership and finishes. -> {outcome: cleared|kept, removed: [names], reason}."""
    removed = []
    for name in SETUP_FILES:
        reason, present = _home_blocker(home, create_id)
        if reason:
            return {"outcome": "kept", "reason": reason, "removed": removed}
        if name not in present:
            continue
        try:
            os.unlink(os.path.join(home, name))
        except OSError as exc:
            return {"outcome": "kept", "reason": f"could not remove {name} ({type(exc).__name__})", "removed": removed}
        removed.append(name)
    return {"outcome": "cleared", "removed": removed}


def _settle_home(receipt):
    """The home step on a clean (`done`) receipt, in place: clear the room's never-booted setup files so a later create can reuse the name, unless it
    was already cleared. Only `done` clears: a partial or interrupted discard may leave a task that can still start the room. Sets receipt["home"]
    and the receipt's room-home line."""
    room = receipt.get("room") or {}
    if receipt["state"] != "done" or not room.get("room_home") or (receipt.get("home") or {}).get("outcome") == "cleared":
        return
    receipt["home"] = result = _clear_home(room["room_home"], receipt["create_id"])
    if result["outcome"] == "cleared":
        tail = "retired; no never-booted create files remain, so a later create may reuse it (room.log is kept)"
    else:
        tail = ("retired, its files kept; it may block a later create on this folder, and Stew or the Desk reviews it under the normal approvals; "
                f"not cleared: {result['reason']}")
    line, kept = f"room home {room['room_home']} ({tail})", receipt.setdefault("kept", [])
    at = next((i for i, text in enumerate(kept) if text.startswith("room home ")), None)
    if at is None:
        kept.append(line)
    else:
        kept[at] = line


def _settle_home_delete(receipt, deps):
    """P46-20 B and P46-24, the home step of a clean (`done`) receipt whose room home is retired and still there, in place: ask the owner to delete the
    retired room home, once. That is a RETIRED receipt's home (a green create unregistered), or the home a normal Discard KEPT (receipt["home"]
    outcome `kept`: a booted room's state\\ and chairs\\ stay, _clear_home never touches them, so without this request the dead home sits as garbage
    and burns the room id). A request ever filed for this home and create comes back from the broker, never a second one; a refusal (the broker's
    proof or no broker) is named and a repeat tries again. A partial or interrupted receipt files nothing. Sets receipt["home_delete"]
    {request, ask, state?} or {refused} and rewrites the receipt's room-home line. Nothing in the home is read here."""
    room = receipt.get("room") or {}
    home_kept = (receipt.get("home") or {}).get("outcome") == "kept" and deps.home_request is not None      # no home broker wired: a kept home keeps today's receipt exactly
    if not (receipt.get("retired") or home_kept) or receipt["state"] != "done" or not room.get("room_home"):
        return
    state = dict(receipt.get("home_delete") or {})
    if "request" not in state:
        try:
            if deps.home_request is None:
                raise RuntimeError("no delete broker is wired here")
            filed = deps.home_request(room["room_home"], receipt["create_id"])
            state = {"request": filed["id"], "ask": filed["ask"], **({"state": filed["state"]} if filed.get("state") else {})}
        except Exception as exc:                        # noqa: BLE001 - the broker's refusal is the reason; the home stays as it is
            state = {"refused": _says(exc)}
    receipt["home_delete"] = state
    home = room["room_home"]
    if "request" in state:
        last = f" (last recorded state: {state['state']})" if state.get("state") else ""
        line = f"room home {home} (retired; delete request {state['request']} was filed and none is filed again; consult its answer on the Desk{last})"
    else:
        line = f"room home {home} (retired, its files kept; not deleted: {state['refused']}; repeat Discard tries again)"
    kept = receipt.setdefault("kept", [])
    at = next((i for i, text in enumerate(kept) if text.startswith("room home ")), None)
    if at is None:
        kept.append(line)
    else:
        kept[at] = line


def _settle_folder(receipt, deps, save=None):
    """The folder step on a final receipt, in place: move the folder unless it already moved, then file the one delete request unless one was ever
    filed (a filed request is final for the folder, whatever the owner answered). `save` writes the receipt: it runs right after the move, so a receipt
    that fails later still says the folder moved and a repeat only files-or-finds the request (Deletes.file_once). Sets receipt["folder"] and
    rewrites the receipt's folder line."""
    if deps.trash is None:                      # a caller with no trash broker keeps Phase 1's receipt exactly
        return
    folder = dict(receipt.get("folder") or {})
    if not receipt.get("project_dir"):       # a Phase 1 receipt keeps the path only in its kept line; the broker still proves the folder's own stamp
        found = next(filter(None, map(KEPT_FOLDER.match, receipt.get("kept", []))), None)
        if found:
            receipt["project_dir"] = found.group(1)
    if folder.get("outcome") not in ("trashed", "gone"):          # both are final: a path that is back later is not this receipt's to move
        why = _folder_refusal(receipt, deps)
        folder = {"outcome": "refused", "reason": why} if why else {}
        if not why and _absent(receipt["project_dir"]):
            folder = {"outcome": "gone"}
        elif not why:
            try:
                folder = {"outcome": "trashed", "entry": deps.trash(receipt["project_dir"], receipt["create_id"])["entry"]}
            except Exception as exc:                    # noqa: BLE001 - the broker's refusal is the reason, every other failure is named
                folder = {"outcome": "refused", "reason": _says(exc)}
        if folder["outcome"] == "trashed" and save is not None:
            receipt["folder"] = folder
            save()
    if folder["outcome"] == "trashed" and "request" not in folder:
        try:
            if deps.request is None:
                raise RuntimeError("no delete broker is wired here")
            filed = deps.request(folder["entry"])
            folder.update(request=filed["id"], ask=filed["ask"], **({"state": filed["state"]} if filed.get("state") else {}))
            folder.pop("unfiled", None)
        except Exception as exc:                        # noqa: BLE001 - the move stands; the receipt names the missing request
            folder["unfiled"] = _says(exc)
    receipt["folder"] = folder
    path = receipt.get("project_dir") or "the project folder"
    if folder["outcome"] == "refused":
        line = f"project folder {path} {EXISTING_FOLDER if receipt.get('existing') else '(holds .git; the owner removes it)'}; not moved: {folder['reason']}"
    elif folder["outcome"] == "gone":
        line = f"project folder {path} was already gone; nothing to move"
    elif "request" in folder:
        last = f" (last recorded state: {folder['state']})" if folder.get("state") else ""      # a saved state is history, never today's answer
        outcome = f"delete request {folder['request']} was filed and none is filed again; consult its answer on the Desk{last}"
        line = f"project folder {path} moved to the Steward's trash/{folder['entry']}; {outcome}"
    else:
        line = (f"project folder {path} moved to the Steward's trash/{folder['entry']}; no delete request filed ({folder['unfiled']}); "
                "repeat Discard files it")
    kept = receipt.setdefault("kept", [])
    at = next((i for i, text in enumerate(kept) if text.startswith("project folder ")), None)
    if at is None:
        kept.insert(0, line)
    else:
        kept[at] = line


def _finish(store, record, receipt, state, deps, **fields):
    """Write the final receipt, then drop the live record, then run the folder step on that final receipt (`_repeat`). A record that will not drop
    stays flagged; the repeat call drops it. The folder step comes last so a receipt that fails to take its result is already final: the repeat
    finds the request Deletes already holds (file_once) and records it, never asking the owner twice."""
    receipt.update(state=state, **fields)
    receipt.pop("blocked", None)
    try:
        _write(store, receipt)
    except OSError as exc:
        raise StepError(500, f"the discard happened but its receipt was not written ({type(exc).__name__}); repeat Discard to write it") from None
    _drop(store, record["create_id"])
    return _repeat(store, receipt, deps)


def _drop(store, create_id):
    """Remove the live record, or fail loud: the receipt is written and the record stays flagged, so a repeat Discard drops it."""
    if not store.drop(create_id):
        raise StepError(500, "the discard is recorded in its receipt, but the live create record would not be removed; repeat Discard to remove it")


def _close_interrupted(store, record, receipt, room_id, deps):
    """The row is gone and its tasks, credentials and link are unproved: `interrupted`, never `done`, with the owner and next step named."""
    pending = [{"what": "the room's tasks, credentials and Steward link were not confirmed removed", "owner": OWNER,
                "next": f"check the scheduled tasks for room {room_id} and revoke its credential and link by hand"}]
    return _finish(store, record, receipt, "interrupted", deps, residuals=pending, undone={"room": GONE})


def _confirm_gone(receipt, deps, save):
    """Make the proof an already-unregistered room's Discard could not: re-prove the row is still absent and the retained home still carries
    this create's stamp, then have deps.confirm do unregister's cleanup from the receipt's own room (id, port, home, project_dir) and judge its
    answer with _residuals, as an unwind does. All clean -> `done` (the folder step follows); a named residual -> `partial`. Anything unproved,
    a refusal or a failing call leaves the receipt `interrupted` and untouched, and a repeat tries again."""
    room, project = receipt.get("room") or {}, receipt.get("project_dir")
    if deps.confirm is None or not project or any(room.get(key) is None for key in ("id", "port", "room_home")):
        return
    try:
        if _row(room["id"]) is not None or not _stamped(room["room_home"], receipt["create_id"]):
            return
        answer = deps.confirm({"id": room["id"], "port": room["port"], "room_home": room["room_home"], "project_dir": project})
        residuals = _residuals(answer, room["id"], room["room_home"])
    except Exception:                                    # noqa: BLE001 - an unconfirmed cleanup stays interrupted
        return
    receipt.update(state="partial" if residuals else "done", residuals=residuals,
                   undone={"room": "already unregistered; its cleanup was confirmed by this discard", "tasks": answer.get("tasks"),
                           "credential": answer.get("credential"), "steward_link": answer.get("steward_link")})
    save()


def _unwind(store, record, receipt, deps, create_id, fresh):
    """Steps 4 and 5: unregister_core with the refusal read, then the receipt's final state. The room has already been proved ours and inactive.
    `fresh` is true only on the first call: a repeat cannot prove an earlier attempt had no effect, so it never clears the flag."""
    room_id = receipt["room_id"]
    before_link, before_row = _link(deps, room_id), _row(room_id)
    try:
        answer = deps.unregister(room_id)
    except Exception as exc:                        # noqa: BLE001 - every outcome is read back, none is assumed
        status = getattr(exc, "status", 500)
        message = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"
        after_row, after_link = _row(room_id, strict=False), _link(deps, room_id)
        if fresh and isinstance(exc, deps.refusal) and before_row is not None and after_row is not None and "unreadable" not in before_link \
                and after_link == before_link:
            record.pop("discarding", None)           # proved pre-effect: nothing happened, so nothing stays
            store.save(record)
            receipt_path(store, create_id).unlink(missing_ok=True)
            raise StepError(status, message)
        receipt.update(state="blocked", blocked=f"{message} (link {before_link} -> {after_link}; row {'present' if after_row else 'gone or unreadable'})")
        try:
            _write(store, receipt)
        except OSError:
            pass
        raise StepError(409, f"the discard may have undone part of this create and stopped: {message}. The flag and receipt are kept; "
                             "repeat Discard to finish") from None
    residuals = _residuals(answer, room_id, receipt["room"]["room_home"])
    return _finish(store, record, receipt, "partial" if residuals else "done", deps, residuals=residuals,
                   undone={"room": "unregistered", "tasks": answer.get("tasks"), "credential": answer.get("credential"), "steward_link": answer.get("steward_link")})


def _resume(store, record, deps, create_id):
    """The repeat call: the flag is set and a receipt exists."""
    receipt = load_receipt(store, create_id)
    if receipt is None:
        raise StepError(409, "this create is flagged as discarding but its receipt is missing; nothing is changed, see the create's record")
    if receipt["state"] in FINAL:                     # the record would not drop last time
        _drop(store, create_id)
        return _repeat(store, receipt, deps)
    room_id = receipt["room_id"]
    if room_id is None:
        return _finish(store, record, receipt, "done", deps, residuals=[], undone={"room": "none was registered"})
    row = _row(room_id)
    if row is not None:
        if not _stamped(row["room_home"], create_id):
            raise StepError(409, f"room {room_id} is registered but is not provably this create's (its create stamp does not match); nothing is changed")
        _inactive(deps, room_id)
        return _unwind(store, record, receipt, deps, create_id, fresh=False)
    if _stamped(receipt["room"]["room_home"], create_id):      # a home survives an unregister: the row went, the rest is unproved
        return _close_interrupted(store, record, receipt, room_id, deps)
    raise StepError(409, f"room {room_id} is gone from the registry and its home no longer carries this create's stamp; "
                         "the discard is not provably this create's work, nothing is changed")


def _repeat(store, receipt, deps):
    """A Discard whose record is gone: a final receipt only re-runs the folder step (moves a folder not yet moved, files a request never filed);
    the room's unwind is done and a filed request is never filed again. The receipt is rewritten only when the step changed it. An `interrupted`
    receipt of a room that was already gone is confirmed first (_confirm_gone), so a proved cleanup reaches `done` and the folder step."""
    if receipt["state"] not in FINAL:
        return view(receipt)
    def save():
        try:
            _write(store, receipt)
        except OSError as exc:
            raise StepError(500, f"a step ran but the receipt was not written ({type(exc).__name__}); repeat Discard") from None
    if receipt["state"] == "interrupted" and receipt.get("undone") == {"room": GONE}:
        _confirm_gone(receipt, deps, save)
    before = {key: receipt.get(key) for key in ("folder", "kept", "project_dir", "home", "home_delete")}
    if not receipt.get("retired"):                  # a retired receipt's home keeps its stamp: it is the proof of the home
        _settle_home(receipt)
    _settle_folder(receipt, deps, save)
    _settle_home_delete(receipt, deps)
    if before != {key: receipt.get(key) for key in before}:
        save()
    return view(receipt)


def _new_receipt(record, room_id, room, deps):
    """The pending receipt of `record`'s create: what it made, what it pushed, what a discard leaves. `room` is {id, room_home, port} or None."""
    create_id, scaffold, remote, push = record["create_id"], _step(record, "scaffold"), _step(record, "remote"), _step(record, "push")
    return {"create_id": create_id, "state": "pending", "room_id": room_id, "ts": deps.clock(), "room": room,
            "scaffold": {key: (scaffold.get("applied") or scaffold.get("echo") or {}).get(key) for key in ("mode", "group", "canon_group")},
            "remote": {"owner": record["form"].get("owner"), "repo": record["form"].get("repo"),
                       "created": (remote.get("applied") or {}).get("created"), "state": remote.get("state")},
            "push": {"state": push.get("state"), "echo": push.get("echo"),
                     "tip": (push.get("intent") or {}).get("tip"), "applied": push.get("applied") is not None, "nothing_sent": _nothing_sent(push)},
            "built_new": built_new(create_flow.Ctx(record)), "existing": _existing(record), "project_dir": record["form"].get("project_dir"),
            "guest": record["form"].get("guest"), "kept": _kept(record, room), "residuals": []}


def _retire(store, record, deps):
    """P46-20: the folder step for a GREEN create whose room is already unregistered. Proves the row absent, the registry step's recorded room this
    record's own (id and project folder), the home stamped with this create_id, and deps.confirm's cleanup (tasks, credential, link) back; then writes
    a `retired` receipt, done or partial, and runs the folder step. Nothing proved, nothing written. A repeat finishes through a `done` receipt; a
    `partial` one (a named residual) proves and confirms again, so a residual fixed by hand lets the retire finish."""
    create_id, room_id = record["create_id"], record.get("room_id")
    receipt = load_receipt(store, create_id)
    if receipt is not None and receipt.get("retired") and receipt["state"] == "done":
        return _repeat(store, receipt, deps)           # a partial retire moved nothing, so it proves and confirms again below and rewrites itself
    if room_id and _row(room_id) is not None:
        raise StepError(409, "this create finished green and its room is registered; unregister the room instead (its folder follows)")
    entry = (_step(record, "registry").get("applied") or {}).get("entry") or {}
    home, port, project = entry.get("room_home"), entry.get("port"), record["form"].get("project_dir")
    try:
        same_folder = registry.same_path(entry.get("project_dir"), project)
    except registry.RegistryError:                   # a missing or relative path is no match
        same_folder = False
    if not room_id or entry.get("id") != room_id or not (home and port and project) or not same_folder:
        raise StepError(409, "this create finished green, but its registry step does not record a room that matches this create; nothing is changed")
    if not _stamped(home, create_id):
        raise StepError(409, f"room {room_id} is gone from the registry and its home does not carry this create's stamp; nothing proves it was this create's")
    if deps.confirm is None:
        raise StepError(409, "no cleanup confirmation is wired here; nothing is changed")
    try:
        answer = deps.confirm({"id": room_id, "port": port, "room_home": home, "project_dir": project})
        residuals = _residuals(answer, room_id, home)
    except Exception as exc:                         # noqa: BLE001 - an unconfirmed cleanup moves nothing
        raise StepError(409, f"the room's tasks, credential and link were not confirmed removed ({_says(exc)}); nothing is changed, repeat Discard") from None
    receipt = _new_receipt(record, room_id, {"id": room_id, "room_home": home, "port": port}, deps)
    receipt.update(state="partial" if residuals else "done", retired=True, residuals=residuals,
                   undone={"room": "unregistered before this retire; its cleanup was confirmed", "tasks": answer.get("tasks"),
                           "credential": answer.get("credential"), "steward_link": answer.get("steward_link")})
    try:
        _write(store, receipt)
    except OSError as exc:
        raise StepError(500, f"the retire happened but its receipt was not written ({type(exc).__name__}); repeat Discard") from None
    return _repeat(store, receipt, deps)


def retire(store, create_id, deps):
    """The unregister routes' call after a Create-made room is unregistered: _retire under the create's own lock. -> the receipt view."""
    lock = store.lock(create_id)
    if not lock.acquire(blocking=False):
        raise StepError(409, "a step of this create is running now; try again when it settles")
    try:
        record = store.load(create_id)
        if record is None:
            raise StepError(404, f"no create record {create_id}")
        if create_flow.outcome(record) != "green":
            raise StepError(409, "this create did not finish green; Discard it instead")
        return _retire(store, record, deps)
    finally:
        lock.release()


def discard(store, create_id, deps):
    """Run (or finish) one discard. Raises StepError for a refusal; -> the receipt view."""
    lock = store.lock(create_id)
    if not lock.acquire(blocking=False):             # the watch or a Resume is inside this create: never wait on a step that may be mid-effect
        raise StepError(409, "a step of this create is running now; try again when it settles")
    try:
        record = store.load(create_id)
        if record is None:
            receipt = load_receipt(store, create_id)
            if receipt is None:
                raise StepError(404, f"no create record {create_id}")
            return _repeat(store, receipt, deps)
        if record.get("discarding"):
            return _resume(store, record, deps, create_id)
        if create_flow.outcome(record) == "green":
            return _retire(store, record, deps)
        _refuse_if_unsafe(record)
        room_id = _room_for(record, create_id)
        row = _row(room_id) if room_id else None
        if row is not None:
            if not _stamped(row["room_home"], create_id):
                raise StepError(409, f"room {room_id} is registered but is not provably this create's (its create stamp does not match); "
                                     "the flow never unregisters what it did not make")
            _inactive(deps, room_id)
        gone = None                                   # the record names a room whose row is already gone: only its stamped home can say it was ours
        if room_id and row is None:
            entry = (_step(record, "registry").get("applied") or {}).get("entry") or {}
            if not (entry.get("room_home") and _stamped(entry["room_home"], create_id)):
                raise StepError(409, f"room {room_id} is gone from the registry and the registry step's recorded home does not carry this create's "
                                     "stamp (or none was recorded); nothing proves it was this create's, and nothing is changed")
            gone = {"id": room_id, "room_home": entry["room_home"], "port": entry.get("port")}
        room = {key: row[key] for key in ("id", "room_home", "port")} if row is not None else gone
        receipt = _new_receipt(record, room_id if room else None, room, deps)
        try:
            _write(store, receipt)
        except OSError as exc:
            raise StepError(500, f"the discard receipt was not written ({type(exc).__name__}); nothing was changed") from None
        record["discarding"] = {"ts": deps.clock()}
        try:
            store.save(record)
        except StepError:
            receipt_path(store, create_id).unlink(missing_ok=True)
            raise
        create_flow.cancel_watch(create_id)
        if gone:
            return _close_interrupted(store, record, receipt, room_id, deps)
        if row is None:
            return _finish(store, record, receipt, "done", deps, residuals=[], undone={"room": "none was registered"})
        return _unwind(store, record, receipt, deps, create_id, fresh=True)
    finally:
        lock.release()
