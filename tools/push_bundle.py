"""Desk own-user bundle producer, by hand: `python -m tools.push_bundle <workspace> <repo> <commit> --git <git.exe>` from the
checkout root. The push tool makes this bundle itself (room/push_bundle.py); this stays for a manual run."""
import argparse

from pushbroker import policy
from room.push_bundle import produce


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace")
    parser.add_argument("repo")
    parser.add_argument("commit_oid")
    parser.add_argument("--git", required=True)
    args = parser.parse_args()
    try:
        print(produce(args.workspace, args.repo, args.commit_oid, args.git))
    except policy.Refused as error:
        parser.exit(2, "REFUSED: " + str(error) + "\n")


if __name__ == "__main__":
    main()
