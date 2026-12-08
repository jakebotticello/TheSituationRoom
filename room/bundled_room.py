"""room.bundled_room (P49-27): the trigger file for the TSaR project room that ships with the package, and the CLI that arms it.

    python -m room.bundled_room arm

`<machine>\\bundled_room.json` is {"version": 1, "state": "pending" | "seeded" | "failed", "create_id": null | 32 hex, "reason": null | text}.
`room.init --bundled-room` writes it pending as its eighth file; `arm` writes it on a machine that is already seeded. Neither ever overwrites.
The switchboard reads it once at start (switchboard_rooms.seed_bundled) and, through the one Create writer (create_core), registers and scaffolds
one room on the person's own clone (config.json's product_root), PAUSED: no task, daemon or seat exists until the person resumes that create.
This module only owns the file and the form; it imports no room.config (a bare machine has no registry row to bind).
"""
import argparse
import json
import re
import sys

from . import jsonstore, machine_config, registry

FILE = "bundled_room.json"
STATES = ("pending", "seeded", "failed")
CREATE_ID = re.compile(r"[0-9a-f]{32}")
REASON_CAP = 500
DISPLAY_NAME = "TSaR"


class BundledError(RuntimeError):
    """A refusal, worded for the person; the file's own state is left as it was."""


def path():
    return registry.machine_path().parent / FILE


PREVIEW_KEYS = ("roster", "preference", "first", "auto_start")       # the friends preview's optional keys: all absent on the normal path
PREFERENCES = machine_config.VENDOR_CHOICES          # the selections: the machine config's `vendors` takes the same three
VENDORS = ("claude", "codex")
PREVIEW_OC_MODEL = "claude-sonnet-5-5"     # the preview's one Claude chair (orch 1392060): a friend's plan may not run the Claude fallback's 1M window


def first_for(preference):
    """The one provider the sample chair runs on, derived and never chosen: Claude when it is selected (alone or with Codex), Codex only for Codex alone."""
    return "codex" if preference == "codex" else "claude"


def _doc(state, create_id=None, reason=None, *preview):
    doc = {"version": 1, "state": state, "create_id": create_id, "reason": None if reason is None else str(reason)[:REASON_CAP]}
    return {**doc, **{key: value for key, value in zip(PREVIEW_KEYS, preview) if value is not None}}


def initial_text(*preview):
    """The pending file as room.init and `arm` create it. The preview keys (PREVIEW_KEYS, in order) are left out, which is the default team, unless
    given: `roster` [] is the OC alone, `preference` is what the person selected (claude, codex or both), `first` the one provider the single chair
    runs on, and `auto_start` true the person's disclosed intent that the chair starts once that provider's auth and pin verify."""
    return json.dumps(_doc("pending", None, None, *preview), indent=2) + "\n"


def _preview_problem(raw):
    """-> why the preview keys are wrong, or None: roster is [], and preference and first come together, with first one of the selected providers."""
    if "roster" in raw and raw["roster"] != []:
        return "roster must be [] (the OC alone); it is absent for the default team"
    if ("preference" in raw) != ("first" in raw):
        return "preference and first come together"
    if "auto_start" in raw and (raw["auto_start"] is not True or "preference" not in raw):
        return "auto_start is true, and only on a trigger that holds a preference"
    if "preference" in raw:
        if "roster" not in raw:
            return "preference needs the empty roster"
        if raw["preference"] not in PREFERENCES or raw["first"] not in VENDORS:
            return f"preference is one of {list(PREFERENCES)} and first one of {list(VENDORS)}"
        if raw["preference"] != "both" and raw["first"] != raw["preference"]:
            return "first must be the selected provider"
    return None


def load():
    """-> the validated document, None when the file is absent; BundledError naming why when it is anything else."""
    file = path()
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise BundledError(f"{FILE} at {file} will not read ({type(exc).__name__})") from None
    keys = {"version", "state", "create_id", "reason"}
    if not isinstance(raw, dict) or not keys <= set(raw) or set(raw) - keys - set(PREVIEW_KEYS) or raw["version"] != 1 or raw["state"] not in STATES \
            or not (raw["create_id"] is None or (isinstance(raw["create_id"], str) and CREATE_ID.fullmatch(raw["create_id"]))) \
            or not (raw["reason"] is None or isinstance(raw["reason"], str)):
        raise BundledError(f"{FILE} at {file} is not a bundled-room document (it takes {sorted(keys)} and the optional {list(PREVIEW_KEYS)})")
    problem = _preview_problem(raw)
    if problem:
        raise BundledError(f"{FILE} at {file}: {problem}")
    return raw


def save(state, create_id=None, reason=None):
    """Replace the document (atomic), keeping the preview keys the file holds. The seed is the only caller after the file exists."""
    held = load() or {}
    jsonstore.write_atomic(path(), _doc(state, create_id, reason, *(held.get(key) for key in PREVIEW_KEYS)))


def form():
    """-> the one Create form of the bundled room: _base_form, plus the preview's roster ([], the OC alone) and, when the one chair runs on Codex,
    its oc_vendor. A Claude-first preview sends no oc_vendor (the Create default is Claude) and names its chair's model, PREVIEW_OC_MODEL."""
    doc = load() or {}
    chair = {"codex": {"oc_vendor": "codex"}, "claude": {"oc_model": PREVIEW_OC_MODEL}}.get(doc.get("first"), {})
    return {**_base_form(), **({"roster": doc["roster"]} if "roster" in doc else {}), **chair}


def _base_form():
    """-> the form built from config.json's product_root: start_now false, and no git, owner, repo, account or roster key, so git, remote and
    push skip and the default team is seeded."""
    try:
        root = machine_config.load().get("product_root")
    except machine_config.MachineConfigError as exc:
        raise BundledError(str(exc)) from None
    if not root:
        raise BundledError("config.json has no product_root; run `python -m room.init` first")
    return {"display_name": DISPLAY_NAME, "project_dir": root, "scaffold": True, "start_now": False}


def arm():
    """Write the pending file. -> its path. Refuses by name, writing nothing, when there is no product_root, the file is there, or a room already
    points at the clone."""
    wanted = _base_form()["project_dir"]
    try:
        rows = registry.load().values()
        taken = any(registry.same_path(row["project_dir"], wanted) for row in rows)
    except registry.RegistryError as exc:
        raise BundledError(f"the registry will not read: {exc}") from None
    if taken:
        raise BundledError("a room is already registered on the product clone; there is nothing to seed")
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(file, "x", encoding="utf-8", newline="\n") as stream:
            stream.write(initial_text())
    except FileExistsError:
        raise BundledError(f"{file} already exists; arm never overwrites it") from None
    except OSError as exc:
        raise BundledError(f"{file} was not written ({type(exc).__name__})") from None
    return str(file)


def widen(preference):
    """Widen a preview machine's selection, claude -> both or codex -> both, by a Setup re-run. -> {"action": "widened" | "unchanged", "preference", "first",
    "vendors"}, each read back. It writes the preference here and the machine config's `vendors`, and nothing else: `first`, the create id, the claim and
    the seats stay. Narrowing and a swap are refused by name, as is a machine that is not a preview. The config is written first, so a failure between
    the two files is finished by running the same widen again. A running room reads `vendors` once at boot: the caller owns the restart that applies it."""
    held = load()
    if held is None or "preference" not in held:
        raise BundledError("this machine was not seeded as a preview, so there is no selection to widen")
    if preference not in PREFERENCES:
        raise BundledError(f"the selection is one of {list(PREFERENCES)}")
    current = held["preference"]
    if preference not in (current, "both"):
        raise BundledError(f"{current} to {preference} narrows or swaps the selection, which setup never does; only {current} to both widens it")
    try:
        machine_config.set_key(machine_config.VENDORS_KEY, preference)
    except machine_config.MachineConfigError as exc:
        raise BundledError(str(exc)) from None
    if current != preference:
        jsonstore.write_atomic(path(), {**held, "preference": preference})
    after = load()
    vendors = machine_config.load().get(machine_config.VENDORS_KEY)
    if after["preference"] != preference or vendors != preference:
        raise BundledError(f"widened to {preference} but the files read back {after['preference']} and {vendors}")
    return {"action": "widened" if current != preference else "unchanged", "preference": preference, "first": after["first"], "vendors": vendors}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("action", choices=("arm", "widen"))
    parser.add_argument("preference", nargs="?", choices=PREFERENCES, help="with widen: the selection to widen to")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(widen(args.preference) if args.action == "widen" else {"armed": arm()}))
    except BundledError as exc:
        print(f"bundled_room: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
