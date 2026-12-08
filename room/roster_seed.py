"""P46-3: a new room's seats, written at Create Room and read at the room's first boot.

    build(project_dir, roster, cfg, grants=(), oc_vendor=None) -> {seat id: Chair}    the OC and the form's roster, on the role defaults, the DESK with its grants
    check(chairs, project_dir, cfg)                        the one judgement, shared by write and load; raises by name
    write(home, chairs, project_dir, cfg) -> sha256        <room_home>/roster_seed.json, atomic, checked first, read back through load
    load(home, project_dir, cfg) -> {seat id: Chair} | None   None only when there is no file; an unreadable one stops the boot

The file is the seat registry's own row shape ({"chairs": {id: row}}), so each row is judged by roomconfig.parse_chair, and the whole by
check_one_holder and check_capacity, exactly as any seat is. runtime.load_config replaces the one-OC seed with it; seatreg.boot then seeds
the registry from it ONCE with each role's default permissions, and an existing registry is never reseeded. A file that will not do stops
the boot by name. A seat the form leaves out is absent. No secret is in it.

Defaults: the OC `orch` (Claude, the project tree, Remote Control; a form's oc_vendor codex seats a Codex OC without Remote Control, which is Claude's); DESK on the project tree; the REV seat on the other vendor from the OC
(LIMITED review, models.review_mode, when no default Codex build is pinned: on the OC's vendor with another underlying model);
every other role on room.toml's `new_seat` default for it, in its own folder. Permissions are the role defaults seatreg.boot seeds, plus
the DESK's two grants (GRANTABLE: Configs and Delete) when the Create form asks: owner D2 room:1004957 pre-ticks both, per room they untick
either. An omitted list is none; no other permission and no other seat carries a grant in the seed (revw 1005189).
"""
import dataclasses
import json
import os
import pathlib

from . import jsonstore, models, roomconfig
from . import roles as role_table
from .roomconfig import RoomConfigError

SEED_FILE = "roster_seed.json"
DEFAULT_ROSTER = ("DESK", "REV", "VAL", "QCA")          # an ENG is only ever on request: it is named in the form's roster
OC_VENDORS = ("claude", "codex")                        # the vendors a new room's OC may run on (the preview's first provider)
MAX_SEATS = 16                                         # bounds: a form roster is a handful of seats
MAX_BYTES = 65536                                       # and its file a few KB; more is not a roster
GRANTABLE = ("configs", "delete")                       # the permissions a DESK may be seeded with, in the one order they are stored
_NOT_THE_SEEDS = {"arc": None, "exe": None, "mods": False, "stream": False, "mail": "hook", "team": None}   # fields only the owner sets


def _vendor(role, cfg, oc_vendor, oc_model):
    seat = cfg.role_seats.get(role) or {}
    vendor = models.selected_vendor() or seat.get("vendor") or oc_vendor
    if role == "REV" and models.review_mode() == "limited":    # no default Codex build is pinned (P49-8): the OC's vendor, another underlying model
        return oc_vendor, models.reviewer_model(oc_vendor, oc_model)
    if role == "REV" and vendor == oc_vendor:               # a reviewer never shares the OC's vendor (owner 727291)
        vendor = next(v for v in models.vendors() if v != oc_vendor)
    return vendor, seat.get("model") if seat.get("vendor") == vendor else None


def build(project_dir, roster, cfg, grants=(), oc_vendor=None, oc_model=None):
    """The OC plus one seat per name in `roster` (role names or aliases; repeats make more seats). An OC or an unknown role is refused.
    `grants` is the form's desk_grants: a list of GRANTABLE names, no repeat, stored in GRANTABLE order on the DESK; a nonempty one with no
    DESK in the roster is refused. () is none. `oc_vendor` is the OC's vendor, exactly one of OC_VENDORS; left out it is the machine's one selected vendor
    (models.selected_vendor), else today's Claude. `oc_model` is the model the OC's own row names for that vendor; left out it names none. Remote Control is Claude's, so it is on for a Claude OC and off for a Codex one, which the chair
    parser would refuse otherwise."""
    if oc_vendor is None:
        oc_vendor = models.selected_vendor() or "claude"
    if not isinstance(project_dir, str) or not os.path.isabs(project_dir):
        raise RoomConfigError("roster: project_dir must be an absolute path")
    if type(oc_vendor) is not str or oc_vendor not in OC_VENDORS:
        raise RoomConfigError(f"roster: oc_vendor must be one of {list(OC_VENDORS)}")
    if not isinstance(roster, (list, tuple)) or not all(isinstance(r, str) for r in roster):
        raise RoomConfigError("roster must be a list of role names")
    if (not isinstance(grants, (list, tuple)) or not all(isinstance(g, str) and g in GRANTABLE for g in grants)
            or len(set(grants)) != len(grants)):
        raise RoomConfigError(f"roster: desk_grants must be a list of {list(GRANTABLE)} with no repeat")
    project_dir = os.path.normpath(project_dir)             # one spelling: parse_chair reads a workspace back normalised
    chairs ={roomconfig.NEW_ROOM_OC: roomconfig.Chair(vendor=oc_vendor, workspace=project_dir, roles=("OC",), remote_control=oc_vendor == "claude" and not oc_model,      # oc_model marks the bundled preview: no Remote Control prompt or refusal in a friend's hidden pane (orch 1392241)
                                                      models={oc_vendor: oc_model} if oc_model else {})}
    for name in roster:
        role = roomconfig.role_key(name)
        if role not in roomconfig.ROLES or role in ("OC", "STEW"):
            raise RoomConfigError(f"roster: {name!r} is not a seat the form may add (one of {[r for r in roomconfig.ROLES if r not in ('OC', 'STEW')]})")
        vendor, model = _vendor(role, cfg, oc_vendor, dataclasses.replace(cfg, chairs=chairs).model_of(roomconfig.NEW_ROOM_OC))
        prefix, taken = role_table.ROLE_TABLE[role]["name"].lower(), set(chairs)
        seat = prefix if prefix not in taken else next(f"{prefix}{n}" for n in range(2, 100) if f"{prefix}{n}" not in taken)
        desk = role_table.has_behavior([role], "commits")
        chairs[seat] = roomconfig.Chair(vendor=vendor, workspace=project_dir if desk else None, roles=(role,),
                                        models={vendor: model} if model else {},
                                        permissions=tuple(g for g in GRANTABLE if g in grants) if desk else ())
    if grants and not any(c.permissions for c in chairs.values()):
        raise RoomConfigError(f"roster: desk_grants {list(grants)} given and the roster has no DESK to hold them")
    return chairs


def check(chairs, project_dir, cfg):
    """The ONE judgement of a roster, called by write (before the file exists) and by load (after it is read), so the file is never
    writable that the boot would refuse. Raises RoomConfigError by name, or returns. The seed carries role defaults and the DESK's
    GRANTABLE grants only: any other permission, a grant on another seat, an arc, a vendor candidate or a mod/stream/native-mail switch
    is the owner's, per seat, and is refused here."""
    if not isinstance(project_dir, str) or not os.path.isabs(project_dir) or not os.path.isdir(project_dir):
        raise RoomConfigError("roster: project_dir must be an existing absolute folder")
    if not isinstance(chairs, dict) or not 0 < len(chairs) <= MAX_SEATS:
        raise RoomConfigError(f"roster: needs 1 to {MAX_SEATS} seats")
    tree = os.path.normcase(os.path.normpath(project_dir))
    for name, chair in chairs.items():
        if not roomconfig.CHAIR_ID.fullmatch(name) or name.lower() in roomconfig.RESERVED:
            raise RoomConfigError(f"roster: {name!r} is not a chair id")
        for field, default in _NOT_THE_SEEDS.items():
            if getattr(chair, field) != default:
                raise RoomConfigError(f"roster: {name}: {field} is the owner's to set per seat, not the seed's")
        if chair.permissions:
            if not set(chair.permissions) <= set(GRANTABLE) or len(set(chair.permissions)) != len(chair.permissions):
                raise RoomConfigError(f"roster: {name}: permissions is the owner's to set per seat, not the seed's (the DESK alone may carry {list(GRANTABLE)})")
            if not role_table.has_behavior(chair.roles, "commits"):
                raise RoomConfigError(f"roster: {name}: {chair.permissions[0]} is the DESK's grant only")
        if chair.workspace is not None and os.path.normcase(os.path.normpath(chair.workspace)) != tree:
            raise RoomConfigError(f"roster: {name}: workspace is the project tree or its own folder, not {chair.workspace!r}")
    if sum("OC" in c.roles for c in chairs.values()) != 1:
        raise RoomConfigError("roster must seat exactly one OC")
    roomconfig.check_one_holder(chairs)
    roomconfig.check_capacity(chairs, cfg.role_models)


def write(home, chairs, project_dir, cfg):
    """-> the written file's sha256. Judged by check() first; atomic; the home folder must exist; the file is read back through load()
    and must equal `chairs` (a workspace compared as parse_chair reads it, normalised). A write that raises after the replace may leave the
    new file in place: a caller treats a raise as "the seed is unknown", not "the seed is unchanged"."""
    path = pathlib.Path(home) / SEED_FILE
    if not path.parent.is_dir():
        raise RoomConfigError(f"{SEED_FILE}: the room home {str(path.parent)!r} is not a folder")
    try:
        check(chairs, project_dir, cfg)
    except RoomConfigError as exc:
        raise RoomConfigError(f"{SEED_FILE}: {exc}") from exc
    jsonstore.write_atomic(path, {"chairs": {name: roomconfig.chair_row(c) for name, c in chairs.items()}})
    if load(home, project_dir, cfg) != {name: dataclasses.replace(c, workspace=os.path.normpath(c.workspace)) if c.workspace else c
                                        for name, c in chairs.items()}:
        raise RoomConfigError(f"{SEED_FILE}: the file read back different from the roster written")
    return jsonstore.file_sha256(path)


def load(home, project_dir, cfg):
    """-> the file's chairs, or None when there is NO file (the room seeds its one OC as it always did). A file that exists and cannot be
    read, is over MAX_BYTES, will not parse, or that check() or parse_chair refuses stops the boot (RoomConfigError, by name)."""
    path = pathlib.Path(home) / SEED_FILE
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise RoomConfigError(f"{SEED_FILE} exists but will not read ({type(exc).__name__}): {exc}") from exc
    if len(raw) > MAX_BYTES:
        raise RoomConfigError(f"{SEED_FILE} is {len(raw)} bytes; a roster is at most {MAX_BYTES}")
    try:
        rows = json.loads(raw.decode("utf-8")).get("chairs")
    except (ValueError, AttributeError) as exc:
        raise RoomConfigError(f"{SEED_FILE} will not read ({type(exc).__name__}): {exc}") from exc
    if not isinstance(rows, dict) or not rows:
        raise RoomConfigError(f"{SEED_FILE} has no chairs table")
    try:
        chairs = {name: roomconfig.parse_chair(name, row) for name, row in rows.items()}
        check(chairs, project_dir, cfg)
    except RoomConfigError as exc:
        raise RoomConfigError(f"{SEED_FILE}: {exc}") from exc
    return chairs
