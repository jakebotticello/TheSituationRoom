"""The OC's response voice (P40-1, owner 875245): how this room's OC writes to the owner, chosen in the cockpit's Settings.

    state/voice.json     exactly {"voice": <key>}, the room's own file (every room is its own daemon and state dir)
    settings()           {voice, source, options[, error]}: source "default" (no file), "state" (the owner's choice) or "error"
    save(key)            the one write; the key must be in VOICES
    boot_lines()         the section the OC's boot read carries (ledger.boot_slice); [] for the default
    tell_oc(...)         the notice a CHANGED choice sends the seated OC

The cockpit stores only a key. The text each key means lives in VOICES, so the boot read never carries words the owner did not
pick from the table. A file that cannot be read or names an unknown voice reads as the default with source "error", never as
a half-applied voice. A room that never sets one has no file and boots byte-for-byte as before.
"""
from . import config, db, jsonstore, roomconfig

PATH = config.STATE / "voice.json"
DEFAULT = "default"
# key -> (the cockpit's label, the instruction the OC reads at boot; None for the default). The owner names any more voices.
VOICES = {
    DEFAULT: ("Default", None),
    "simple_technical": ("Simple technical",
                         "Write plainly: short sentences, technical terms as they are, each defined once if the owner may not know it. "
                         "No analogies, no padding, no recap of what they just said. Say what is true, what is unknown and what you will do next."),
    "items_first": ("Items first, explanation after",
                    "Lead with the items the owner asked for: the answers, decisions or results, one line each (a single sentence when "
                    "there is one, a list when there are several). Put the explanation after them, only as much as the items need."),
}
OPTIONS = [{"key": key, "label": label} for key, (label, _) in VOICES.items()]


def check(key):
    """Raise ValueError naming what is wrong with a voice key; the one rule the file and the POST share."""
    if not isinstance(key, str) or key not in VOICES:
        raise ValueError(f"voice must be one of {sorted(VOICES)}, got {key!r}")


def settings(path=None):
    """{voice, source, options[, error]}. An override that cannot be read or fails `check` is never taken for the owner's word: it
    reads as the default with source "error" and `error` naming why."""
    try:
        raw = jsonstore.load(path or PATH, strict=True)
        if set(raw) != {"voice"}:
            raise ValueError(f"expected exactly voice, got {sorted(raw)}")
        check(raw["voice"])
    except FileNotFoundError:
        return {"voice": DEFAULT, "source": "default", "options": OPTIONS}
    except (OSError, ValueError, TypeError) as e:
        return {"voice": DEFAULT, "source": "error", "options": OPTIONS, "error": f"{path or PATH}: {e}"}
    return {"voice": raw["voice"], "source": "state", "options": OPTIONS}


def save(key, path=None):
    check(key)
    jsonstore.write_atomic(path or PATH, {"voice": key})


def boot_lines(path=None):
    """The OC boot read's voice section as lines, or [] for the default (and for a file that cannot be trusted)."""
    text = VOICES[settings(path)["voice"]][1]
    return [] if text is None else ["## Response voice (owner, Settings)", text, ""]


def tell_oc(store, log, arc, key):
    """Say a changed voice once to the arc's seated OC (directives._tell_oc's pattern). -> {"told": event id, "to": [...]}, or
    {"told": None, "why": ...} when no OC is seated: the saved choice still reaches the next OC at boot. A failure to record
    is the caller's to name; the saved choice stands either way."""
    cfg = roomconfig.current()
    to = [chair for chair in cfg.oc_of(arc) if chair in cfg.chairs]
    if not to:
        return {"told": None, "why": "no OC is seated; the next OC gets this voice at boot"}
    label, text = VOICES[key]
    body = f"The owner set your response voice to {label}." + (f" {text}" if text else " Back to your usual voice.")
    ev = db.record(log, store, frm="room", to=to, kind="say", arc=arc, body=body, meta={"event": "voice_changed", "voice": key})
    return {"told": ev["id"], "to": to}
