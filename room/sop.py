"""The Room SOP card (P21-26; owner room:453425/453452, REV room:453563/454190).

room/sop.md is typed once into the first boot message of every chair generation (Occupancy.arm). A typed ignition is ONE
line (shim.py refuses a newline), so the card is flattened into a single fenced block. A card that cannot be read never
blocks a spawn: the caller logs `sop_card_unavailable` and the payload carries UNAVAILABLE in its place."""
import hashlib
import pathlib

CARD = pathlib.Path(__file__).with_name("sop.md")
UNAVAILABLE = ("Room SOP card unavailable; the room has logged the failure. "
               "Existing instructions and permissions still apply.")


class SopError(Exception):
    """The card could not be read, decoded, or is blank. The reason is bounded for the event."""


def read(path=None):
    """-> (the card's text, sha256 of its original bytes). Raises SopError on a missing, unreadable, undecodable or
    whitespace-only card, and on nothing else."""
    try:
        raw = (path or CARD).read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise SopError(f"{type(e).__name__}: {e}"[:200]) from e
    if not text.strip():
        raise SopError("the card is empty")
    return text, hashlib.sha256(raw).hexdigest()


def block(text):
    """The card flattened into the one-line fenced block a typed ignition carries (the legacy path, no canon wired)."""
    return f"[ROOM SOP CARD] {' '.join(text.split())} [END ROOM SOP CARD]"


def load(path=None):
    """-> (the one-line fenced block, sha256 of the card's bytes). Raises SopError as `read` does."""
    text, digest = read(path)
    return block(text), digest
