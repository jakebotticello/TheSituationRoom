"""room.init (P49-2, G134): the first-run seed of a machine that has never run TSaR.

    python -m room.init --universal <abs folder> --universal-docs <name.md> [<name.md> ...] --product-root <abs path to this clone> [--time-zone <IANA name>] [--bundled-room | --preview]

`--universal-docs` names the person's own universal canon files in the folder, in boot order (the first is their rules doc). There are no
default names and no scan of the folder: the person says which files are theirs. `--time-zone` (P49-23) names the machine's working zone, an IANA
name such as America/Chicago (`tzutil /g` shows Windows' own name for it); it is checked against the zone data before any write. Left out, the machine
reads UTC. A machine already seeded takes its zone from `python -m room.set_zone`; init never touches a seeded machine.
`--bundled-room` (P49-27) adds an eighth file, the pending trigger of the TSaR room on this clone (room.bundled_room); a machine seeded without it
takes `python -m room.bundled_room arm`. `--preview` is `--bundled-room` with a roster of none written into that file: the sample room seats its OC alone.

Writes the SEVEN files a bare clone is missing (eight with --bundled-room), each through the code that already owns it, and nothing else. It makes
no project room: the registry starts empty, and the first room is created from the cockpit, or by the switchboard's one-time seed of the trigger.

    machine\\rooms.json            no rows                  via room.registry_import (validated, published without overwriting)
    machine\\canon_sources.json    group universal          via room.canon_import
    machine\\canon_floor.json      the universal docs       via room.canon_import
    machine\\canon_decls.json      {}                       the relay declarations: empty, so no relay seat is declared
    machine\\decls_moved           empty                    the marker canon_decls gates its writes on (config._decls_default reads canon_decls.json with or without it)
    switchboard_secret\\flags.json {"canon": true, "letters": true}   the switchboard's canon and room-to-room mail routes (flags.SWITCHBOARD_KEYS)
    machine\\config.json           {universal_root, universal_docs, product_root[, time_zone]}  room.machine_config
    machine\\bundled_room.json     {state: pending, ...}    only with --bundled-room, via room.bundled_room

It refuses, by name and before any write, when ANY of the files it would write already exists (it never merges, repairs or overwrites), when
LOCALAPPDATA is unset, or when --universal-docs is not a valid list (machine_config.check_docs) or the universal folder lacks a
non-empty file for any name on it: the person's own content is required and init authors none. A step that fails after others ran removes the files
THIS run made, so a re-run is not blocked by its own debris. Every step echoes done or failed with its reason, and the JSON answer names
each path. It does not create a task, write a vendor MCP entry, touch ~/.claude.json or ~/.codex, install, or start a daemon.

Imports no room.config (a bare machine has no registry, and config binds a room home at import). The switchboard_secret folder is
therefore spelled here, and tests/test_init.py pins it to its owner (resolve.switchboard_secret_dir).
"""
import argparse
import json
import os
import pathlib
import sys
import tempfile

from . import bundled_room, canon_import, flags, machine_config, registry, registry_import


class InitError(RuntimeError):
    """A refusal or a failed step. `step` names it, `done` the steps that passed (and were then undone when files were made)."""

    def __init__(self, step, message, done=()):
        super().__init__(f"{step}: {message}")
        self.step, self.message, self.done = step, message, list(done)


def _local():
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise InitError("check", "LOCALAPPDATA is not set")
    return pathlib.Path(base) / "TSaR"


def outputs(bundled=False):
    """-> {name: Path}: the seven files, in the order they are written, and the eighth (the bundled-room trigger) when `bundled`."""
    machine = registry.machine_path().parent
    secret = _local() / "switchboard_secret"
    return {"rooms.json": registry.machine_path(), "canon_sources.json": machine / "canon_sources.json",
            "canon_floor.json": machine / "canon_floor.json", "canon_decls.json": machine / "canon_decls.json",
            "decls_moved": machine / "decls_moved", "flags.json": secret / flags.FILE,
            "config.json": machine_config.path(), **({bundled_room.FILE: bundled_room.path()} if bundled else {})}


def _universal_group(root):
    """The universal docs sit at the folder's root, so it serves ".", not scaffold's `canon` (which would serve nothing)."""
    return {"root": str(root), "serve_dirs": ["."], "ignore_dirs": [], "ignore_files": [], "watch": True}


def _docs(value):
    """The --universal-docs names, validated by the one rule the config reader applies."""
    try:
        return machine_config.check_docs(list(value or []))
    except ValueError as exc:
        raise InitError("check", f"--universal-docs {exc}") from exc


def _universal(value, docs):
    try:
        root = registry._path(value, "--universal", exists=True)
    except registry.RegistryError as exc:
        raise InitError("check", str(exc)) from exc
    bare = [name for name in docs if not (pathlib.Path(root) / name).is_file() or not (pathlib.Path(root) / name).stat().st_size]
    if bare:
        raise InitError("check", f"{root} needs a non-empty {' and '.join(bare)}: boot reads them, and init does not write them")
    return root


FRAME_FILES = ("run.cmd", "setup.cmd")      # the frame launcher's layout under <clone>\frame (launcher/TSaR.cs:26-28, frame/run.cmd)


def _product_root(value):
    """The clone the launcher and the cockpit frame run from. peer.frame_image reads it back from config.json."""
    try:
        root = registry._path(value, "--product-root", exists=True)
    except registry.RegistryError as exc:
        raise InitError("check", str(exc)) from exc
    bare = [f"frame/{name}" for name in FRAME_FILES if not (pathlib.Path(root) / "frame" / name).is_file()]
    if bare:
        raise InitError("check", f"{root} is not a TSaR clone: {' and '.join(bare)} missing")
    return root


def _zone(value):
    """The --time-zone name, validated by the reader's rule and the real zone lookup; None when not given."""
    if value is None:
        return None
    try:
        return machine_config.check_known_zone(value)
    except ValueError as exc:
        raise InitError("check", f"--time-zone {exc}") from exc


def preflight(universal, product_root, docs, time_zone=None, bundled=False):
    """-> (universal root, product root, the docs, the paths to write, the zone or None) or raises InitError. Writes nothing."""
    paths = outputs(bundled)
    held = [name for name, path in paths.items() if os.path.lexists(path)]
    if held:
        raise InitError("check", f"{', '.join(held)} already exists; init seeds a fresh machine only and never overwrites")
    docs = _docs(docs)
    return _universal(universal, docs), _product_root(product_root), docs, paths, _zone(time_zone)


def _create(path, text):
    """Make `path` with `text`, never over an existing file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    except FileExistsError:
        raise InitError("write", f"{path} appeared during the run; not overwritten") from None


def _json(data):
    return json.dumps(data, indent=2) + "\n"


def _providers(preview, preference, first):
    """-> (preference, first) for a preview, None otherwise; InitError before any write when a provider flag is given without --preview, is not
    one of the known names, or `both` has no --first, or the first is not among the selected."""
    if not preview:
        if preference is not None or first is not None:
            raise InitError("check", "--provider and --first belong to --preview")
        return None
    preference = preference or "claude"
    if preference not in bundled_room.PREFERENCES:
        raise InitError("check", f"--provider is one of {list(bundled_room.PREFERENCES)}")
    if first is None and preference == "both":
        raise InitError("check", "--provider both needs --first, the one provider the sample chair runs on")
    first = first or preference
    if first not in bundled_room.VENDORS or (preference != "both" and first != preference):
        raise InitError("check", f"--first {first} is not among the selected provider ({preference})")
    return preference, first


def run(universal, product_root, docs, time_zone=None, bundled=False, preview=False, preference=None, first=None):
    """Seed the machine. -> {"action": "seeded", "steps": [{"step", "outcome", "path"}], "time_zone": the zone the config reads back}, plus
    "roster", "preference" and "first" (what the trigger reads back) for a `preview`; raises InitError. `preview` writes the bundled-room trigger
    with roster [] (the OC alone), the selected provider(s) (`preference`: claude, codex or both; default claude) and the one `first` the chair runs on."""
    choice = _providers(preview, preference, first)
    bundled = bundled or preview
    universal, product, docs, paths, zone = preflight(universal, product_root, docs, time_zone, bundled)
    made, steps = [], []

    def done(name, path):
        made.append(path)
        steps.append({"step": name, "outcome": "done", "path": str(path)})

    try:
        with tempfile.TemporaryDirectory() as stage:
            stage = pathlib.Path(stage)
            (stage / "rooms.json").write_text(_json({"version": 1, "rooms": {}}), encoding="utf-8")
            registry_import.import_registry(stage / "rooms.json", paths["rooms.json"])
            done("registry", paths["rooms.json"])
            (stage / "sources.json").write_text(_json({"universal": _universal_group(universal)}), encoding="utf-8")
            (stage / "floor.json").write_text(_json({"floor": [f"universal/{name}" for name in docs]}), encoding="utf-8")
            canon_import.import_config(stage / "sources.json", stage / "floor.json", paths["canon_sources.json"].parent)
            done("canon_sources", paths["canon_sources.json"])
            done("canon_floor", paths["canon_floor.json"])
        _create(paths["canon_decls.json"], "{}\n")
        done("decls", paths["canon_decls.json"])
        _create(paths["decls_moved"], "")
        done("decls_marker", paths["decls_moved"])
        _create(paths["flags.json"], _json({"canon": True, "letters": True}))
        done("flags", paths["flags.json"])
        _create(paths["config.json"], _json({"universal_root": universal, "universal_docs": docs, "product_root": product,
                                             **({machine_config.ZONE_KEY: zone} if zone else {})}))
        written = machine_config.load(paths["config.json"])          # the reader must accept what init wrote
        done("machine_config", paths["config.json"])
        if bundled:
            _create(paths[bundled_room.FILE], bundled_room.initial_text(*([[], *choice, True] if preview else ())))
            done("bundled_room", paths[bundled_room.FILE])
            trigger = bundled_room.load()               # the reader must accept what init wrote, as for the config
    except (InitError, registry.RegistryError, OSError, machine_config.MachineConfigError) as exc:
        for path in reversed(made):
            path.unlink(missing_ok=True)
        step = exc.step if isinstance(exc, InitError) else "write"
        text = exc.message if isinstance(exc, InitError) else str(exc)
        raise InitError(step, f"{text}; removed this run's files: {[p.name for p in made] or 'none'}", [s["step"] for s in steps]) from exc
    echo = {"action": "seeded", "steps": steps, "time_zone": written.get(machine_config.ZONE_KEY, machine_config.DEFAULT_ZONE)}      # the echo: what the reader holds, not what was asked
    return {**echo, **{key: trigger[key] for key in bundled_room.PREVIEW_KEYS}} if preview else echo


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--universal", required=True)
    parser.add_argument("--universal-docs", required=True, nargs="+", metavar="NAME.md")
    parser.add_argument("--product-root", required=True)
    parser.add_argument("--time-zone", default=None, metavar="IANA_NAME", help="the machine's working zone, e.g. America/Chicago (default UTC)")
    parser.add_argument("--bundled-room", action="store_true", help="also leave the trigger that registers the TSaR room on this clone at the switchboard's first start")
    parser.add_argument("--preview", action="store_true", help="the friends preview: the bundled-room trigger, with a roster of none, so the sample room seats its OC alone")
    parser.add_argument("--provider", default=None, metavar="claude|codex|both", help="with --preview: the provider(s) the person selected (default claude)")
    parser.add_argument("--first", default=None, metavar="claude|codex", help="with --preview: the one provider the sample chair runs on (needed for both)")
    args = parser.parse_args(argv)
    try:
        result = run(args.universal, args.product_root, args.universal_docs, args.time_zone, args.bundled_room, args.preview, args.provider, args.first)
    except InitError as exc:
        print(f"init: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
