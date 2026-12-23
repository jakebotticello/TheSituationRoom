"""key_helper.py: the chair's apiKeyHelper. Claude Code runs it for the Anthropic key of a chair launched in API mode and sends its
stdout as the key, so the key never rides the chair's environment (where Claude Code stops at a "use this API key?" prompt).

    python key_helper.py claude --chair <chair> --gen <n|none> --session <uuid> [--red]

The argv is fixed and any other shape is refused by name. --red prints a fixed fake string and never touches the Credential
Manager (the 401 control). Otherwise the stored key goes to stdout and nothing else does. Either way ONE non-secret receipt line
is appended to the chair's own directory first, written from this argv alone, so a launch's echo can be matched to the call.
Every failure is a fixed message and a nonzero exit: a missing key never falls back to a subscription login.
"""
import datetime
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))     # only this installed package root
from room import api_keys, config                                          # noqa: E402

RED_VALUE = "sk-ant-red-control-not-a-key"
RECEIPTS = "key_helper_receipts.jsonl"
CHAIR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")        # spawn.TOKEN_RE
GEN_RE = re.compile(r"^(?:[1-9][0-9]{0,8}|none)$")
SESSION_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class HelperError(Exception):
    """A fixed, key-free refusal."""


def parse(argv):
    """argv after the script name -> (chair, gen, session, red). Anything off the fixed shape raises by name."""
    args = list(argv)
    if not args or args[0] != "claude":
        raise HelperError("the first argument must be the vendor, claude")
    rest, found, red = args[1:], {}, False
    while rest:
        flag = rest.pop(0)
        if flag == "--red":
            if red:
                raise HelperError("--red given twice")
            red = True
        elif flag in ("--chair", "--gen", "--session"):
            if flag in found or not rest:
                raise HelperError(f"{flag} is repeated or has no value")
            found[flag] = rest.pop(0)
        else:
            raise HelperError(f"unknown argument {flag[:20]!r}")
    return (*_required(found), red)


def _required(found):
    """The three fields every call carries, each present and well formed -> (chair, gen, session)."""
    for flag, pattern in (("--chair", CHAIR_RE), ("--gen", GEN_RE), ("--session", SESSION_RE)):
        if flag not in found:
            raise HelperError(f"{flag} is required")
        if not pattern.fullmatch(found[flag]):
            raise HelperError(f"{flag} has a malformed value")
    return found["--chair"], found["--gen"], found["--session"]


def receipt(chair, gen, session, served):
    cdir = config.CHAIRS_ROOT / chair / (f"g{gen}" if gen != "none" else "")
    row = {"chair": chair, "gen": gen, "session": session, "served": served,
           "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    try:
        with open(cdir / RECEIPTS, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        raise HelperError("the receipt could not be written") from None


def run(argv, out):
    chair, gen, session, red = parse(argv)
    if red:
        receipt(chair, gen, session, "served red")
        out.write(RED_VALUE + "\n")
        return 0
    try:
        value = api_keys.KeyStore().for_spawn("claude")
    except api_keys.KeyStoreError as e:       # fixed explanations only, never native exception text
        raise HelperError(str(e)) from None
    receipt(chair, gen, session, "served claude")
    out.write(value + "\n")
    return 0


def main():
    try:
        return run(sys.argv[1:], sys.stdout)
    except HelperError as e:
        sys.stderr.write(f"key helper: {e}\n")
    except BaseException:                      # noqa: BLE001 — no traceback: a frame could carry the key
        sys.stderr.write("key helper: failed\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
