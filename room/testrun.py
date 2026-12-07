"""The test board's runner: `python -m room.testrun` runs every room\\tests\\test_*.py and writes ONE
result file per test file, for the cockpit's test board.

    state\\tests\\tsar\\<suite>.json = {suite, section, label, passed, total, ok, ran_at, checkout, revision, dirty}

`suite` is `<section>.<label>`, and `label` is the file's stem without `test_` (`bridge`, `spawn`): the
name on the disk, never a docstring, which drifts. Last result only, no history; one writer per file
(this runner for `room.*`, web\\tools\\testboard.mjs for `web.*`). The daemon serves these files; `state\\`
itself is never web-served, because it holds room.db and the chair tokens.

    python -m room.testrun              every test file
    python -m room.testrun bridge spawn only those labels

Exits 1 when any suite is red (a failure, an error, an unexpected success, or no tests run), 2 for an unknown
label, 0 otherwise. Builders run tests through this, so
every run lands on the board.
"""
import argparse
import io
import json
import os
import pathlib
import subprocess
import sys
import unittest
from datetime import datetime, timezone

from . import config

TESTS = pathlib.Path(__file__).resolve().parent / "tests"
OUT = config.STATE / "tests" / "tsar"
SECTION = "room"


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def label_of(path):
    stem = pathlib.Path(path).stem
    return stem[len("test_"):] if stem.startswith("test_") else stem


def provenance(top):
    """Where a run happened: {checkout, revision, dirty}. `revision` is the checkout's HEAD ("" when git can't say) and
    `dirty` is true for any change to it, untracked files included, since a new file changes what the run covered."""
    def git(*args):
        return subprocess.run(["git", "-C", str(top), *args], capture_output=True, text=True, timeout=20, check=True).stdout
    try:
        return {"checkout": str(pathlib.Path(top).resolve()), "revision": git("rev-parse", "HEAD").strip(),
                "dirty": bool(git("status", "--porcelain").strip())}
    except (OSError, subprocess.SubprocessError):
        return {"checkout": str(pathlib.Path(top).resolve()), "revision": "", "dirty": True}


def write_result(out_dir, row):
    """Atomically replace <out_dir>\\<suite>.json with `row`."""
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{row['suite']}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(row, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return path


def run_file(path, top, stream, where=None):
    """Run one test file. Returns its board row. A file that will not even load is a RED row, never a missing
    row: a suite that vanished from the board would look like nothing failed (and its old green row would stay).
    An ImportError loads as one failing test; any other load error, a SyntaxError above all, is caught here.
    `where` is the run's provenance, read once per run by `main`."""
    module = ".".join(pathlib.Path(path).resolve().relative_to(pathlib.Path(top).resolve()).with_suffix("").parts)
    label = label_of(path)
    base = {"suite": f"{SECTION}.{label}", "section": SECTION, "label": label}
    try:
        suite = unittest.defaultTestLoader.loadTestsFromName(module)
    except Exception as e:
        stream.write(f"{module}: {type(e).__name__}: {e}\n")
        return {**base, "passed": 0, "total": 0, "ok": False, "error": f"{type(e).__name__}: {e}",
                "ran_at": utc_now(), **(where or {})}
    result = unittest.TextTestRunner(stream=stream, verbosity=1).run(suite)
    bad = len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses)
    return {**base, "passed": result.testsRun - bad - len(result.skipped), "total": result.testsRun,
            "ok": bad == 0 and result.testsRun > 0, "ran_at": utc_now(), **(where or {})}


def main(argv=None, tests=TESTS, out=OUT, top=None):
    ap = argparse.ArgumentParser(prog="python -m room.testrun", description=__doc__.splitlines()[0])
    ap.add_argument("labels", nargs="*", help="only these labels (file stems without test_)")
    args = ap.parse_args(argv)
    top = top or pathlib.Path(tests).resolve().parent.parent
    if str(top) not in sys.path:
        sys.path.insert(0, str(top))
    files = sorted(pathlib.Path(tests).glob("test_*.py"))
    if args.labels:
        files = [f for f in files if label_of(f) in args.labels]
        missing = sorted(set(args.labels) - {label_of(f) for f in files})
        if missing:
            print(f"no such test file: {missing}", file=sys.stderr)
            return 2
    rows, log, where = [], io.StringIO(), provenance(top)
    for f in files:
        rows.append(run_file(f, top, log, where))
        write_result(out, rows[-1])
    width = max((len(r["label"]) for r in rows), default=0)
    for r in rows:
        print(f"{'ok  ' if r['ok'] else 'FAIL'}  {r['label']:<{width}}  {r['passed']}/{r['total']}")
    failed = [r for r in rows if not r["ok"]]
    print(f"\n{sum(r['passed'] for r in rows)} of {sum(r['total'] for r in rows)} passed in {len(rows)} files; "
          f"{len(failed)} red. Board: {out}")
    if failed:
        sys.stderr.write(log.getvalue())      # the failures in full, only when there are some
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
