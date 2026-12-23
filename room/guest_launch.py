"""The guest connector's stable launcher: room.install publishes this file as <install root>\\guest_stdio.py, beside current.txt, so an
app's MCP entry names one path that survives installs and never names a release folder. Plain stdlib, standalone: it runs before any
room code is importable.

Each launch reads current.txt, puts the selected version first on sys.path and runs room.guest.main there with the app's own arguments
(the guest name; ROOM_ID comes from the entry's env). A running connector keeps the version it started from. It never falls back to a
checkout: a missing or malformed pointer, a version without its INSTALLED_REF marker, or one without the connector is stderr plus exit
3, with nothing imported and nothing on stdout (stdout is the app's JSON-RPC channel)."""
import pathlib
import re
import sys

SHA = re.compile(r"[0-9a-f]{40}")


def refuse(why):
    print(f"guest_stdio: {why}", file=sys.stderr)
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
    if not (version / "room" / "guest.py").is_file():
        return refuse(f"{sha} has no room/guest.py")
    sys.path.insert(0, str(version))
    from room import guest
    return guest.main()


if __name__ == "__main__":
    raise SystemExit(main())
