"""The room's Eastern time zone, and the one check that it resolves (P56-10).

Windows ships no time-zone database, and a per-user Python has no `tzdata` package, so a clean machine cannot build
ZoneInfo("America/New_York") and every room entry point dies at `import room.config`. The release carries a pinned copy of the
`tzdata` package (vendor/tzdata, see its VENDORED.txt); eastern() puts it on sys.path AFTER everything else, so a system database
or an installed tzdata still wins and the copy is only the fallback. A zone that is still missing raises TzdataMissing, naming
the zone, the interpreter and where it looked.

Run as a script (`python -I room/tzcheck.py`) it is the install's pre-selection check: stdlib only, exit 0 and one line on stdout when
the zone resolves, exit 1 and the named reason on stderr when it does not."""
import pathlib
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ZONE = "America/New_York"
VENDOR = pathlib.Path(__file__).resolve().parent.parent / "vendor" / "tzdata"


class TzdataMissing(RuntimeError):
    pass


def eastern():
    if str(VENDOR) not in sys.path:
        sys.path.append(str(VENDOR))
    try:
        return ZoneInfo(ZONE)
    except ZoneInfoNotFoundError:
        held = "present but did not resolve it" if VENDOR.is_dir() else "absent"
        raise TzdataMissing(f"tzdata missing: time zone {ZONE} did not resolve on {sys.executable}; there is no system time-zone database "
                            f"or tzdata package, and the vendored copy at {VENDOR} is {held}") from None


if __name__ == "__main__":
    try:
        eastern()
    except TzdataMissing as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
    print(f"{ZONE} resolves on {sys.executable}")
