"""room.vendor_mcp (P49-6, G134): writes the canon MCP entry `tsar` into the person's Claude and Codex configs.

    python -m room.vendor_mcp [--claude] [--codex] [--signed-in] [--python <exe>] [--forwarder <canon_stdio.py>]

With neither --claude nor --codex it does both. The entry is `<python> <forwarder>`: the interpreter and the canon forwarder room.install
publishes (install.STDIO_LAUNCHER). `--python` defaults to the interpreter room.install recorded in %LOCALAPPDATA%\\TSaR\\app\\python.txt
(P49-18; no fallback, a missing file refuses by name) and `--forwarder` to %LOCALAPPDATA%\\TSaR\\app\\canon_stdio.py.

Before any vendor call it needs the person's word that both tools are signed in: `--signed-in`, or a typed `yes` on a terminal. A run with
neither refuses. It never overwrites: an existing `tsar` entry that equals the wanted one is left alone, a different one is shown and refused
by name, and only an absent one is written, then read back and compared. No message quotes the person's entry or a vendor tool's own text
(an argument or environment value can be a credential): a refusal names the fields that differ and the exit code.

    Claude  through the vendor CLI only (`claude mcp get|add --scope user tsar`), in the caller's environment, so CLAUDE_CONFIG_DIR is the
            CLI's own business. This code never opens ~/.claude.json: it holds the person's sign-in. An absent server is the CLI's
            "No MCP server found..." (older) or 'No MCP server named "tsar"...' (2.1.329, exit 1, P49-25); anything else nonzero refuses
            as "cannot tell", including the same text for another server's name.
    Codex   append-only to $CODEX_HOME/config.toml (default ~/.codex): the file is parsed with tomllib, the table is appended after the
            person's own text without rewriting it, the result is parsed BEFORE the write and again after it. `codex mcp add` is not used:
            it needs a terminal and its readback shape is unmeasured (P49-5 measured the table, not the CLI).
"""
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import tomllib

from . import cli_path, install, preview_setup

CLI_TIMEOUT_S = 60
ABSENT = re.compile(r'no mcp server (?:found|named "tsar")', re.I)       # both measured forms; another server's name never matches


class VendorError(RuntimeError):
    """A refusal or a failed step for one vendor, worded for the person."""


def wanted(python, forwarder):
    """-> (command, args) of the entry: validated, so a readback match means the entry points at something real."""
    try:
        python = python or install.read_python()                         # the interpreter room.install recorded; no fallback
        forwarder = forwarder or str(install.default_root() / install.STDIO_LAUNCHER)
    except install.InstallError as exc:
        raise VendorError(f"{exc}; or pass --python and --forwarder") from exc
    if not pathlib.Path(python).is_file():
        raise VendorError(f"--python {python} is not a file")
    if not pathlib.Path(forwarder).is_file():
        raise VendorError(f"the canon forwarder {forwarder} does not exist; run room.install first or pass --forwarder")
    return str(python), [str(forwarder)]


def _cli(*argv):
    exe = cli_path.find(argv[0])
    if not exe:
        raise VendorError(f"{argv[0]} is not on PATH: install it and sign in first")
    try:
        done = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=CLI_TIMEOUT_S, stdin=subprocess.DEVNULL,
                              env={**os.environ, **(preview_setup.pinned_vars(exe) or {})})       # a preview's pinned CLI never updates itself
    except (OSError, subprocess.SubprocessError) as exc:
        raise VendorError(f"`{' '.join(argv)}` failed to run: {exc}") from exc
    return done.returncode, ((done.stdout or "") + (done.stderr or "")).strip()


def _field(text, name):
    found = re.search(rf"^\s*{name}:[ \t]*(.*)$", text, re.M)
    return found.group(1).strip() if found else None


def _claude_differs(text, command, args):
    """-> the NAMES of the fields of `claude mcp get` that differ from the wanted entry. Never a value: the entry and the CLI's
    diagnostics belong to the person and can carry credentials (a command argument, the environment, headers)."""
    want = {"Type": "stdio", "Command": command, "Args": " ".join(args)}
    return [name for name, value in want.items() if _field(text, name) != value]


def claude(command, args):
    """-> "written" | "unchanged"; raises VendorError (refused, or the readback disagrees). No message quotes the person's entry or
    the CLI's own text: only exit codes and field names."""
    code, text = _cli("claude", "mcp", "get", "tsar")
    if code == 0:
        differs = _claude_differs(text, command, args)
        if not differs:
            return "unchanged"
        raise VendorError(f"Claude already has a different `tsar` entry (its {', '.join(differs)} differ from the wanted one), so nothing was "
                          "written; run `claude mcp get tsar` to see it")
    if not ABSENT.search(text):
        raise VendorError(f"cannot tell whether Claude has a `tsar` entry (claude mcp get exit {code}), so nothing was written")
    code, _ = _cli("claude", "mcp", "add", "--scope", "user", "tsar", "--", command, *args)
    if code:
        raise VendorError(f"claude mcp add failed (exit {code})")
    code, text = _cli("claude", "mcp", "get", "tsar")
    differs = _claude_differs(text, command, args) if code == 0 else ["(get failed)"]
    if differs:
        raise VendorError(f"Claude's readback of `tsar` does not match what was written (claude mcp get exit {code}; differs: {', '.join(differs)})")
    return "written"


def _toml_str(value):
    return json.dumps(str(value))               # a JSON string is a valid TOML basic string


def codex_path():
    return pathlib.Path(os.environ.get("CODEX_HOME") or pathlib.Path.home() / ".codex") / "config.toml"


def _parse(text, path):
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise VendorError(f"{path} is not valid TOML ({exc}); nothing was written") from exc


def _codex_differs(table, command, args):
    """-> why an existing [mcp_servers.tsar] is not the wanted entry, as names only (never a value: an arg or env can be a credential).
    enabled = false counts as different: codex.py's gate treats a disabled tsar as missing."""
    if not isinstance(table, dict):
        return ["it is not a table"]
    want = {"command": command, "args": args}
    why = [f"{key} differs" for key, value in want.items() if table.get(key) != value]
    why += ["enabled is not true"] if table.get("enabled", True) is not True else []
    return why + [f"key `{key}` is extra" for key in table if key not in ("command", "args", "enabled")]


def codex(command, args):
    """-> "written" | "unchanged"; raises VendorError."""
    path = codex_path()
    try:
        old = path.read_text(encoding="utf-8") if path.exists() else ""
    except (OSError, UnicodeError) as exc:
        raise VendorError(f"cannot read {path}: {exc}") from exc
    servers = _parse(old, path).get("mcp_servers")
    table = servers.get("tsar") if isinstance(servers, dict) else None
    if table is not None:
        differs = _codex_differs(table, command, args)
        if not differs:
            return "unchanged"
        raise VendorError(f"Codex already has a different [mcp_servers.tsar] in {path} ({'; '.join(differs)}), so nothing was written")
    gap = "" if not old or old.endswith("\n\n") else ("\n" if old.endswith("\n") else "\n\n")
    new = f"{old}{gap}[mcp_servers.tsar]\ncommand = {_toml_str(command)}\nargs = [{', '.join(_toml_str(a) for a in args)}]\n"
    _parse(new, path)                           # an inline `mcp_servers = {...}` makes the appended table invalid: caught before the write
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "a", encoding="utf-8", newline="\n") as stream:
            stream.write(new[len(old):])
    except OSError as exc:
        raise VendorError(f"cannot write {path}: {exc}") from exc
    got = (tomllib.loads(path.read_text(encoding="utf-8")).get("mcp_servers") or {}).get("tsar")
    if got is None or _codex_differs(got, command, args):
        raise VendorError(f"the readback of [mcp_servers.tsar] in {path} does not match what was appended")
    return "written"


def signed_in(flag, stdin=None, stdout=None):
    """The explicit sign-in step: the flag, or a typed yes on a terminal. Anything else refuses before a vendor call."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    if flag:
        return
    if not stdin.isatty():
        raise VendorError("sign in to Claude Code and Codex first, then re-run with --signed-in (no terminal to ask on)")
    stdout.write("Sign in to Claude Code and Codex now if you have not. Type yes when both are signed in: ")
    stdout.flush()
    if stdin.readline().strip().lower() != "yes":
        raise VendorError("not confirmed signed in; nothing was written")


def run(vendors, python=None, forwarder=None, flag=False, stdin=None, stdout=None):
    """-> {"claude"/"codex": outcome}; an outcome is "written", "unchanged" or "refused: <why>". Raises VendorError before any vendor call."""
    command, args = wanted(python, forwarder)
    signed_in(flag, stdin, stdout)
    out = {}
    for name, step in (("claude", claude), ("codex", codex)):
        if name in vendors:
            try:
                out[name] = step(command, args)
            except VendorError as exc:
                out[name] = f"refused: {exc}"
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--claude", action="store_true")
    parser.add_argument("--codex", action="store_true")
    parser.add_argument("--signed-in", action="store_true", help="the person has signed in to both tools")
    parser.add_argument("--python")
    parser.add_argument("--forwarder")
    args = parser.parse_args(argv)
    vendors = {v for v in ("claude", "codex") if getattr(args, v)} or {"claude", "codex"}
    try:
        result = run(vendors, args.python, args.forwarder, args.signed_in)
    except VendorError as exc:
        print(f"vendor_mcp: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 1 if any(v.startswith("refused") for v in result.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
