"""P56-2: the switchboard's and the Steward's ports, one machine setting (the Room's own 8787 and every registered room's port are NOT here).

    ports.load()        -> {"switchboard": int, "steward": int}: the saved pair, else 8780 / 8781
    ports.save(values)  the one writer: exactly these two keys, validated, written whole and atomically, read back and returned
    ports.resolve(...)  install's step: keep a port that is free or held by the identity-proven product, else pick and save a free one
    python -m room.ports --show | --set switchboard=N [--set steward=N]      the update path (it echoes the stored pair)

`SWITCHBOARD` and `STEWARD` are read once at import: room.switchboard_port.PORT and room.service.PORT take them, so every reader of those two
follows. A running process keeps the pair it started with; the next start reads the file. The file is `%LOCALAPPDATA%\\TSaR\\machine\\ports.json`,
beside the machine registry. A leaf: it imports no room module at the top (registry imports it, to keep these ports out of room allocation)."""
import argparse
import json
import os
import pathlib
import socket
import sys
import tempfile

DEFAULTS = {"switchboard": 8780, "steward": 8781}
KEYS = tuple(DEFAULTS)
LOW, HIGH = 1024, 65535
ROOM_PORT = 8787                    # the Room itself (registry.TSAR_PORT): never a choice here
PICK_FROM, PICK_TO = 8770, 8786     # a pick comes from here: below 8787 and below create's first port (8788, registry.py), so a pick never meets one


class PortsError(ValueError):
    """The ports setting cannot be read, validated or written; the text names the file or the key."""


class Unprovable(PortsError):
    """A proof could not tell this product from a stranger on a held port (it timed out: a host binds before it serves). `resolve` refuses by name
    and saves nothing; the CLI's --set guard counts the port as the product's. Raised by install.product_proofs, the typed path from switchboard_ctl's
    HealthTimeout and the Steward identity probe's timeout."""


def path():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return pathlib.Path(base) / "TSaR" / "machine" / "ports.json"


def _read(file):
    """-> the stored pair (validated apart from the room-port check), or None when no file exists."""
    try:
        text = pathlib.Path(file).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as e:
        raise PortsError(f"{file} cannot be read ({type(e).__name__})") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise PortsError(f"{file} is not valid JSON") from None
    return _check(data, f"{file}: ")


def _check(values, where="", taken=()):
    """The pair `values` names, validated: exactly KEYS (an unknown key refused by name), ints in range, distinct, not 8787 nor in `taken`."""
    if not isinstance(values, dict):
        raise PortsError(f"{where}ports must be an object")
    unknown = sorted(set(values) - set(KEYS))
    if unknown:
        raise PortsError(f"{where}unknown key {unknown[0]!r}; the keys are {', '.join(KEYS)}")
    missing = [k for k in KEYS if k not in values]
    if missing:
        raise PortsError(f"{where}missing key {missing[0]!r}")
    for key in KEYS:
        value = values[key]
        if type(value) is not int or not LOW <= value <= HIGH:
            raise PortsError(f"{where}{key} must be an integer from {LOW} to {HIGH}, not {value!r}")
        if value == ROOM_PORT or value in taken:
            raise PortsError(f"{where}{key} {value} belongs to a room")
    if values["switchboard"] == values["steward"]:
        raise PortsError(f"{where}switchboard and steward cannot share port {values['switchboard']}")
    return {key: values[key] for key in KEYS}


def load(file=None):
    """-> the saved pair, or the defaults when nothing is saved."""
    return _read(file or path()) or dict(DEFAULTS)


def room_ports():
    """Every port a registered room holds (read lazily: registry imports this module). A machine with no registry file has no rooms (host.conflicts
    reads it the same way); a registry that exists and will not read refuses."""
    from . import registry
    if not registry.PATH.exists():
        return set()
    try:
        return {row["port"] for row in registry.load().values()}
    except (OSError, ValueError, registry.RegistryError) as e:
        raise PortsError(f"the room registry would not read ({type(e).__name__}); a port cannot be checked against its rooms") from None


def save(values, file=None, taken=None):
    """The one writer. `values` holds any of the keys; the rest keep their stored (or default) value. The pair is validated whole, written atomically
    and READ BACK; what is returned is what the file now holds, never what was asked."""
    file = pathlib.Path(file or path())
    if not isinstance(values, dict):
        raise PortsError("ports must be an object")
    unknown = sorted(set(values) - set(KEYS))
    if unknown:
        raise PortsError(f"unknown key {unknown[0]!r}; the keys are {', '.join(KEYS)}")
    merged = _check({**load(file), **values}, taken=room_ports() if taken is None else taken)
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".ports-", suffix=".tmp", dir=file.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(merged, indent=2) + "\n")
        os.replace(temp, file)
    except BaseException:
        pathlib.Path(temp).unlink(missing_ok=True)
        raise
    stored = _read(file)
    if stored != merged:
        raise PortsError(f"{file} reads back {stored}, not {merged}")
    return stored


def _bindable(port):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def resolve(ours, file=None, taken=None, free=_bindable):
    """Install's step. `ours[name](port)` is True only when the identity-proven product answers there; False or any raise is a stranger, except
    `Unprovable` (a holder that timed out: it may be this product still starting), which refuses the install by name with nothing saved. A saved
    (else default) port is KEPT when it is free or ours; only a stranger's holder gets a new choice, the first free port in PICK_FROM..PICK_TO that
    no room holds (the room registry is read only then, so a fresh machine with free ports needs none), saved with `save`. Nothing is written
    when nothing changed, and nothing is stopped. -> {"switchboard", "steward", "source", "why": {name: text}, "changed": bool}; `source` is
    "default" (nothing saved), "saved" or "picked"."""
    file = pathlib.Path(file or path())
    stored = _read(file)
    wanted = stored or dict(DEFAULTS)
    held_by_rooms = None
    chosen, why = {}, {}
    for name in KEYS:
        port = wanted[name]
        if free(port):
            why[name] = f"{port} is free"
        else:
            try:
                proven = bool(ours[name](port))
            except Unprovable:
                raise
            except Exception:                   # noqa: BLE001: any other way of not proving the product there makes the holder a stranger
                proven = False
            if proven:
                why[name] = f"{port} is held by this product"
            else:
                if held_by_rooms is None:
                    held_by_rooms = {ROOM_PORT, *(room_ports() if taken is None else taken)}
                port = next((p for p in range(PICK_FROM, PICK_TO + 1)
                             if p not in held_by_rooms and p not in chosen.values() and p not in wanted.values() and free(p)), None)
                if port is None:
                    raise PortsError(f"{name}: port {wanted[name]} is held by another program and no port from {PICK_FROM} to {PICK_TO} is free")
                why[name] = f"{wanted[name]} is held by another program; picked {port}"
        chosen[name] = port
    changed = chosen != wanted
    if changed:
        save(chosen, file, held_by_rooms)        # a changed pair is always a pick, so the rooms' ports were read above
    return {**chosen, "source": "picked" if changed else ("saved" if stored else "default"), "why": why, "changed": changed}


def _product_proofs():
    """The CLI's default identity proofs, install's (the operator CLI that may import switchboard_ctl: test_switchboard_rooms keeps every other
    room module off it). Imported here, not at the top: this module is a leaf that service and registry import."""
    from . import install
    return install.product_proofs()


SWITCHBOARD, STEWARD = (lambda pair: (pair["switchboard"], pair["steward"]))(load())


def _running(proofs=None, free=_bindable):
    """-> the names whose CURRENT port the product holds, or may hold (an `Unprovable` timeout counts: a stranger's holder is not "running", a
    holder that cannot be told apart is not let through). A running host and every room keep the pair they started with, so a change made under
    them would leave them asking the old ports."""
    proofs = proofs or _product_proofs()
    current = load()
    running = []
    for name in KEYS:
        if free(current[name]):
            continue
        try:
            if proofs[name](current[name]):
                running.append(name)
        except Unprovable:
            running.append(name)
        except Exception:               # noqa: BLE001: any other way of not proving the product there makes the holder a stranger
            pass
    return running


def main(argv=None, proofs=None, free=_bindable):
    parser = argparse.ArgumentParser(prog="room.ports", description="The switchboard's and the Steward's ports.")
    parser.add_argument("--show", action="store_true", help="print the stored pair")
    parser.add_argument("--set", action="append", default=[], metavar="KEY=PORT", help="set switchboard=N and/or steward=N (applies at the next start)")
    args = parser.parse_args(argv)
    try:
        if args.set:
            values = {}
            for item in args.set:
                key, _, text = item.partition("=")
                if not text.isdigit():
                    raise PortsError(f"--set takes KEY=PORT with a whole number, not {item!r}")
                values[key] = int(text)
            running = _running(proofs, free)
            if running:
                raise PortsError(f"the {' and '.join(running)} of this product holds (or may hold: it did not answer in time) its current port; stop "
                                 f"the host first (a running host and the rooms keep the ports they started with); nothing was changed")
            result = save(values)
        elif args.show:
            result = load()
        else:
            parser.error("give --show or --set KEY=PORT")
    except PortsError as e:
        print(f"ports: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
