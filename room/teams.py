"""The team record (P51): state\\teams.json, {"teams": {team id: {label, assignment, orch_ref, arc}}}. Membership is NOT here: it is each
seat's `Chair.team`, so there is one source of truth and no members list to drift (roomconfig.check_teams holds the rule).

This module only reads, validates and writes the file. It takes no lock: Seats (seatreg.py) calls it under its registry lock, so
the record and the chair rows change together. A file that exists and will not read raises TeamError and stops the caller,
never reads as "no teams" (reseeding over it would orphan every seat's team)."""
import os

from . import arcid, config, jsonstore
from .roomconfig import TEAM_ID

KEYS = ("label", "assignment", "orch_ref", "arc")
EDITABLE = ("label", "assignment", "orch_ref")          # the arc is fixed at create
LIMITS = {"label": 60, "assignment": 2000, "orch_ref": 80}


class TeamError(ValueError):
    """A team record or request refused, by name."""


def path(seats_path=None):
    """The team file beside the seat registry: state\\teams.json for the room's own, a sibling for a test's."""
    base = config.SEATS if seats_path is None else seats_path
    return os.path.join(os.path.dirname(str(base)), "teams.json")


def check_id(team):
    if not (isinstance(team, str) and TEAM_ID.fullmatch(team)):
        raise TeamError(f"a team id is {TEAM_ID.pattern} (lowercase, at most 16), got {team!r}")
    return team


def check_fields(fields, where, whole):
    """`fields` -> a clean {key: value} or TeamError. `whole`: every key is required (a stored row); else any subset of EDITABLE."""
    if not isinstance(fields, dict):
        raise TeamError(f"{where} must be an object")
    allowed = KEYS if whole else EDITABLE
    extra = sorted(set(fields) - set(allowed))
    if extra:
        raise TeamError(f"{where} does not take {extra}; it takes {list(allowed)}" + ("" if whole else " (a team's arc never changes)"))
    missing = [k for k in KEYS if whole and k not in fields]
    if missing:
        raise TeamError(f"{where} needs {missing}")
    out = {}
    for key, value in fields.items():
        if key == "arc":
            if not (isinstance(value, str) and arcid.ARC_RE.fullmatch(value)):
                raise TeamError(f"{where}: arc must match {arcid.ARC_RE.pattern}, got {value!r}")
        elif key == "orch_ref" and value is None:
            pass
        elif not (isinstance(value, str) and value.strip() and len(value) <= LIMITS[key]):
            raise TeamError(f"{where}: {key} must be a nonempty string of at most {LIMITS[key]} characters")
        out[key] = value
    return out


def load(file):
    """-> {team id: row}. Only an absent file is no teams; one that will not read (any other OS error included) or does not check
    raises TeamError."""
    try:
        data = jsonstore.load(file, strict=True)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise TeamError(f"the team record {file} will not read ({e}); repair the file or move it aside") from e
    rows = data.get("teams") if isinstance(data, dict) else None
    if not isinstance(rows, dict):
        raise TeamError(f"the team record {file} has no teams table")
    out = {}
    for team, row in rows.items():
        check_id(team)
        out[team] = check_fields(row, f"team {team}", whole=True)
    return out


def save(file, rows):
    jsonstore.write_atomic(file, {"teams": {t: {k: r[k] for k in KEYS} for t, r in rows.items()}})
