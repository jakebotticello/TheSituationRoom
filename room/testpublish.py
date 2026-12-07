"""Publish one completed main-tree landing run to the Test Board."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from . import config
from .testrun import write_result


MAX_AGE_SECONDS = 2 * 60 * 60


def publish(receipt_path, sha, out_dir=config.TESTS_BOARD, repo=config.PROJECT_DIR, now=None):
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("landing sha must be a 40-character lowercase hex commit id")
    with open(receipt_path, encoding="utf-8") as fh:
        receipt = json.load(fh)
    if Path(receipt["checkout"]).resolve() != Path(repo).resolve():
        raise ValueError("receipt was not produced on the main checkout")
    ran_at = datetime.fromisoformat(receipt["ran_at"].replace("Z", "+00:00"))
    age = ((now or datetime.now(timezone.utc)) - ran_at).total_seconds()
    if not 0 <= age <= MAX_AGE_SECONDS:
        raise ValueError("landing result is stale or in the future")
    if receipt["ok"] is not True or receipt["total"] <= 0:
        raise ValueError("landing result is not a completed green run")
    if receipt.get("revision") != sha or receipt.get("dirty") is not False:      # P37-6 R30: this sha's clean run, not another's
        raise ValueError("receipt is not a clean run of this landing sha")
    row = {"suite": "room.landing", "section": "room", "label": "landing",
           "passed": receipt["passed"], "total": receipt["total"], "ok": True,
           "ran_at": receipt["ran_at"], "revision": sha}
    write_result(out_dir, row)
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt")
    parser.add_argument("sha")
    args = parser.parse_args(argv)
    row = publish(args.receipt, args.sha)
    print(f"Test Board: {row['suite']} {row['passed']}/{row['total']} @ {row['revision'][:8]}")


if __name__ == "__main__":
    main()
