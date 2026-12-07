"""The commit this process's code came from, read once per process.

An installed copy (room.install) carries an INSTALLED_REF file written with it, and that wins. A checkout has no marker
and asks git for HEAD. Either way it names the packaged or launched commit, not which bytes were loaded or whether the
tree was clean: metadata only.
"""
import functools
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
MARKER = ROOT / "INSTALLED_REF"
TIMEOUT_S = 5
UNKNOWN = "unknown"
SHA = re.compile(r"[0-9a-f]{40}")


@functools.cache
def launch_ref():
    """A full sha, or "unknown" (with the reason when a marker is present but unusable); never raises."""
    try:
        text = MARKER.read_text(encoding="ascii")
    except FileNotFoundError:
        return _git_head()
    except (OSError, UnicodeDecodeError) as exc:
        return f"{UNKNOWN} (INSTALLED_REF unreadable: {type(exc).__name__})"
    ref = text.strip()
    return ref if SHA.fullmatch(ref) else f"{UNKNOWN} (INSTALLED_REF is not one full sha)"


def _git_head():
    try:
        done = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                              timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN
    ref = done.stdout.strip()
    return ref if done.returncode == 0 and SHA.fullmatch(ref) else UNKNOWN
