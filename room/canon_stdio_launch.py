"""The canon forwarder's stable launcher: room.install publishes this file as <install root>\\canon_stdio.py, beside current.txt, so a
client entry names one path that survives installs. Plain stdlib, standalone: it runs before any room code is importable.

Each launch reads current.txt, puts the selected version first on sys.path and runs room.canon_stdio.main there. A running
forwarder keeps the version it started from. It never falls back to a checkout: a missing or malformed pointer, a version without
its INSTALLED_REF marker, or one without the forwarder is stderr plus exit 3, with nothing imported and nothing on stdout."""
import pathlib
import re
import sys

SHA = re.compile(r"[0-9a-f]{40}")


def refuse(why):
    print(f"canon_stdio: {why}", file=sys.stderr)
    return 3


def main():
    root = pathlib.Path(__file__).resolve().parent
    try:
        sha = (root / "current.txt").read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError) as exc:
        return refuse(f"current.txt unreadable: {type(exc).__name__}")
    if not SHA.fullmatch(sha):
        return refuse("current.txt is not one full sha")
    version = root / sha
    if not (version / "INSTALLED_REF").is_file():
        return refuse(f"{sha} is not installed (no INSTALLED_REF)")
    if not (version / "room" / "canon_stdio.py").is_file():
        return refuse(f"{sha} has no room/canon_stdio.py")
    sys.path.insert(0, str(version))
    from room import canon_stdio
    return canon_stdio.main()


if __name__ == "__main__":
    raise SystemExit(main())
