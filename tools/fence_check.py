"""The Desk's pre-issuance check that every registered room launched at or after the switchboard_secret fence (P21-2 T2).

    python tools/fence_check.py [--repo <git checkout>]

Read-only: it probes each registered room's /api/identity (switchboard.fleet_rows) and asks git whether FENCE_COMMIT is an ancestor of
the room's code_ref. A room passes only when it is up, answers as its registered id, reports one full sha and descends from the
fence commit. A room PROVED stopped (room_stop: no daemon, no pane, no recorded app-server) prints STOPPED with its evidence and has no
chair to try. Anything else, an empty registry included, fails by name. Exit 0: no FAIL and at least one PASS; 1: any FAIL, or every
room STOPPED (no active room was verified); 2: the registry will not read.

code_ref is launch metadata, not proof of loaded bytes. It is not the whole gate: the Desk also owes one live chair Read under the
real switchboard_secret folder per room, denied with the reason 'secret', with no file content read.
"""
import argparse
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))      # run as a script, sys.path[0] is tools/, not the repo
from room import coderef, switchboard  # noqa: E402

FENCE_COMMIT = "c54c185a7156ceeedcf5640b2e61be4f73e6a22a"      # P21-1 T1 step 3: the commit that added the switchboard_secret fence
GIT_TIMEOUT_S = 10


def _is_ancestor(repo, ancestor, ref):
    """-> (True, "") | (False, why). git exits 1 for "not an ancestor"; any other exit or a hang is the failure's reason."""
    try:
        done = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", ancestor, ref],
                              capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"git did not answer ({type(exc).__name__})"
    if done.returncode == 0:
        return True, ""
    if done.returncode == 1:
        return False, f"{ref[:12]} does not descend from the fence commit {ancestor[:12]}"
    return False, f"git could not compare {ref[:12]} with {ancestor[:12]}: {done.stderr.strip()[:120]}"


def judge(row, repo, ancestor=_is_ancestor):
    """One switchboard room row -> (passed, reason)."""
    if row.get("error"):
        return False, row["error"]
    if not row.get("up"):
        return False, f"port {row.get('port')} is not up"
    ref = row.get("code_ref")
    if not isinstance(ref, str) or not coderef.SHA.fullmatch(ref):
        return False, f"code_ref is not one full sha: {ref!r}"
    return ancestor(repo, FENCE_COMMIT, ref)


def _registered_rows():
    """The fleet gate's rows for the registered rooms, each down one carrying the stopped-room proof. A builtin Steward row is the
    fleet's, not a registered room's: dropped, unless a registered id collides with it, which the gate blocks and this FAILs."""
    rows = switchboard.fleet_rows()
    registered = {row["id"] for row in rows if not row.get("builtin")}
    return [{**row, "error": f"{row['id']} is both a registry row and the builtin Steward"} if row.get("builtin") and row["id"] in registered
            else row for row in rows if not row.get("builtin") or row["id"] in registered]


def check(repo, rooms=_registered_rows, ancestor=_is_ancestor):
    """-> [(room id, passed, reason)], one per registered room; passed is None for a room PROVED stopped (its reason is the
    evidence). An unreadable registry raises (the caller fails loud)."""
    rows = rooms()
    if not rows:
        return [("(none)", False, "the registry holds no rooms; nothing was checked")]
    return [(row["id"], None, row.get("stopped_why") or "") if row.get("stopped") is True
            else (row["id"], *judge(row, repo, ancestor)) for row in rows]


def exit_code(results):
    """0: no FAIL and at least one PASS. 1: any FAIL, or every room STOPPED (no active room was verified)."""
    return 0 if all(passed is not False for _, passed, _ in results) and any(passed for _, passed, _ in results) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=str(coderef.ROOT), help="git checkout holding the fence commit")
    args = parser.parse_args(argv)
    try:
        results = check(args.repo)
    except Exception as exc:           # a registry that will not read is a FAIL, never a quiet skip
        print(f"FAIL registry: {type(exc).__name__}: {exc}")
        return 2
    for room_id, passed, reason in results:
        print(f"{'STOPPED' if passed is None else 'PASS' if passed else 'FAIL'} {room_id}" + (f": {reason}" if reason else ""))
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
