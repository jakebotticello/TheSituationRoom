"""The seat registry (oc#50: oc g21 room:13144, amended by 13169 and 13205; cxc2 room:13210, 22987; oc g37 room:23557):
WHO the chairs are, in room state, published through roomconfig.current() so every reader sees a change on its next call.

    cfg, note = seatreg.boot(toml_cfg)           at boot: the registry, or room.toml's [chairs] seeded into it once
    seats = seatreg.Seats(occupancy, adapters, make_adapter, drop_adapter, record)
    seats.apply("jake", "add", {"name": "eng_cc8", "vendor": "claude", "roles": ["ENG"], "tree": "project"})
    seats.apply("oc", "roles", {"name": "eng_cc8", "roles": ["ENG", "DESK"]})
    seats.apply("oc", "remove", {"name": "eng_cc8"})

SEED ONCE. room.toml's [chairs] is written into the registry only when the registry is absent or empty. After that a
room.toml edit is ignored, and the boot event names the difference, so a seat added from the cockpit is never reverted by
a restart. A registry that exists and will not parse stops the boot: reseeding it would revert every change silently.

AUTHORITY is the caller's, never the request's. The cockpit (the browser token) is the owner and may do anything. A chair's
room tool may, only if the chair holds OC: add, remove, rename (a vacant seat never started) and re-role seats whose
roles are managed_by_manager, and never its own seat. The Steward may also start, stop, recover and rename any seat of
this room's arc, and set vendor and models of an OC, DESK or VAL seat. The room always keeps one OC, and one DESK holder
at most. Remote Control is the owner's alone; an OC holder may set any sealed permission on another seat (oc#204).

ROLE DEFAULTS. roles.toml seeds a new seat or an explicit role gain; a role loss removes its defaults unless another
held role supplies them. Boot never re-grants permissions to existing seats.

ORDER: check, build (the workspace, then the adapter), PERSIST, PUBLISH, record. A failure before the write leaves no
change anywhere. Once the write and the publish are done, the change is true: a failed log row is reported by name in the
echo and in errors, and is never a reason to roll the registry back (cxc2 room:23546).
"""
import contextlib
import dataclasses
import os
import threading

from . import arcid, brake, chair_rename, chrome_sweep, config, hidden_arcs, hidden_seats, huddle, jsonstore, roomconfig, roster, steward, teams, titles
from . import models as catalog          # not `models`: target_chair and the vendor op name a local `models`
from . import roles as role_table
from .adapter import AdapterError
from .occupancy import BadGeneration, Refused, Stale
from .roomconfig import RoomConfigError
from .seating import generation_of

JAKE = "jake"                                  # the cockpit's principal (the browser token)
STEWARD = "steward"                            # P37-19: the Steward's principal; steward_seat.BY
STEWARD_ROLES = ("OC", "DESK", "VAL")          # the roles the Steward seats (steward_seat.REQUIRED) and, for its vendor/models ops, the only seats it touches
STEWARD_OPS = ("vendor", "models")
LEAD_OPS = ("add", "start", "stop", "recover", "busy")   # own-team ENG lifecycle and idle exemption only
STEWARD_LIFECYCLE = ("start", "stop", "recover", "rename")      # P37-21: on any managed seat of this arc, through lifecycle()'s own guards; rename (orch#335) through apply's
TREES = ("own", "project")                     # D1: a sealed choice, never a path. own: <chairs root>\<name>\work
OPS = {"add": ("name", "vendor", "roles", "tree", "models", "arc", "team"), "remove": ("name", "generation"), "restore": ("name",),
       "vendor": ("name", "vendor", "models", "generation"),
       "roles": ("name", "roles"),
       "models": ("name", "models"), "remote_control": ("name", "remote_control"),
       "permission": ("name", "permission", "enabled"), "mods": ("name", "mods"), "mail": ("name", "mail"),
       "stream": ("name", "stream"), "rename": ("name", "to", "at_boot"), "team": ("name", "team")}
EVENTS = {"rename": "seat_renamed","add": "seat_added", "remove": "seat_removed", "restore": "seat_restored", "vendor": "seat_vendor",
          "roles": "seat_roles", "models": "seat_models",
          "remote_control": "seat_remote_control", "permission": "seat_permission", "mods": "seat_mods", "mail": "seat_mail",
          "stream": "seat_stream", "team": "seat_team"}
TEAM_OPS = {"create": ("team", "label", "assignment", "orch_ref", "arc"), "update": ("team", "label", "assignment", "orch_ref"),
            "remove": ("team",), "show": ("team",)}      # the team record's writer (Seats.team_record); the mcp `team` tool is its OC-only door
# RC puts a chair on the owner's phone. OC may set any sealed permission on another chair, never on its own seat (oc#204,
# owner room:161798; it was Git Push and Browser only, room:79038, room:88004).
JAKE_ONLY = ("remote_control",)
# The registry's one-time migration marker (oc#204): role-default permissions were seeded onto the seats then in it.
SEEDED_KEY, SEEDED_TAG = "role_permissions_seeded", "oc#204"


class SeatError(Exception):
    """A seat change refused, by name. `status` is its HTTP answer: 400 bad request, 403 not yours, 404 no such seat,
    409 the room's state refuses it, 500 the room could not do it (nothing changed)."""

    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


@contextlib.contextmanager
def _as_seat_error(prefix=""):
    """The occupancy's refusals as the seat registry's: a refused or stale transition is 409 (or its own status), a
    generation that is not the observed one is 400. `prefix` leads the detail."""
    try:
        yield
    except (AdapterError, Refused, Stale) as e:
        raise SeatError(getattr(e, "status", 409), f"{prefix}{e}") from e
    except BadGeneration as e:
        raise SeatError(400, f"{prefix}{e}") from e


def _check_name(name, chair):
    """Explicit creation accepts current stems or compatible legacy ids; existing rows are never checked here."""
    stem = role_table.ROLE_TABLE[chair.roles[0]]["name"].lower() if chair.roles else None
    if stem is not None and roomconfig.new_id(name, stem):
        return
    role, tag = (chair.roles[0].lower() if chair.roles else None), roomconfig.VENDOR_TAGS.get(chair.vendor)
    m = roomconfig.SEAT_ID.fullmatch(name)
    if name == (steward.PRIMARY if steward.is_steward_room() else "oc") and role == "oc" or (m and role and m["role"] == role and m["tag"] == tag and (m["n"] or role != "eng")):
        return
    raise SeatError(400, f"{name!r} is not a seat name: use primary role stem {stem or 'none'}, bare or numbered "
                         "2 and above, with no leading zero, or a legacy <first role>_<cc|cx>[n] with matching "
                         "vendor and a number on every ENG")


def _with_new_seat(req, cfg):
    """orch#89: an add's request with its primary role's room.toml `new_seat` default filled in. Only an ABSENT vendor
    takes the default vendor; an absent `models` takes the default model when the vendor is the default's. A supplied
    vendor or models (even {}) is left as sent, so a bad one is still refused by name. The result is written into the
    new seat's own row, so it never moves a chair already seated, and a later room.toml edit does not move this one.
    P49-8: in LIMITED review a REV with no vendor follows its arc's owner instead (roster_seed._vendor does this at Create):
    the owner's vendor and, with models absent, catalog.reviewer_model of the owner's model. No owner on the arc: unchanged."""
    roles = req.get("roles")
    role = roomconfig.role_key(roles[0]) if isinstance(roles, list) and roles else None
    if role == "REV" and "vendor" not in req and catalog.review_mode() == "limited":
        arc = req.get("arc") or config.ROOM_ARC
        owner = next((n for n, c in sorted(cfg.chairs.items())
                      if role_table.is_owner(c.roles) and (c.arc or config.ROOM_ARC) == arc), None)
        if owner is not None:
            vendor = cfg.chairs[owner].vendor
            req = {"vendor": vendor, **req}
            if "models" not in req:
                req["models"] = {vendor: catalog.reviewer_model(vendor, cfg.model_of(owner))}
            return req
    seat = cfg.role_seats.get(role) if isinstance(role, str) else None     # a malformed role is parse_chair's 400
    vendor = catalog.selected_vendor() or (seat or {}).get("vendor")       # a machine that selected one vendor seats every new chair on it
    if not vendor:
        return req
    req = {"vendor": vendor, **req}
    if "models" not in req and seat and req["vendor"] == seat["vendor"] and "model" in seat:
        req["models"] = {vendor: seat["model"]}
    return req


def _next_name(req, cfg, guests=()):
    """Pick a seat id while the registry lock is held. Removed relay names stay reserved."""
    roles, vendor = req.get("roles"), req.get("vendor")
    role = roomconfig.role_key(roles[0]) if isinstance(roles, list) and roles else None
    tag = roomconfig.VENDOR_TAGS.get(vendor) if isinstance(vendor, str) else None
    if role not in roomconfig.ROLES or tag is None:
        raise SeatError(400, "add needs a primary role and registered vendor to assign a seat name")
    prefix = role_table.ROLE_TABLE[role]["name"].lower()
    occupied = {name.casefold() for name in (*cfg.chairs, *hidden_seats.load(), *guests)}
    if prefix not in occupied:
        return prefix
    number = 2
    while f"{prefix}{number}" in occupied:
        number += 1
    return f"{prefix}{number}"


def _read(path):
    """The registry's rows, {name: row}, or None when there is no file. A file that exists and will not do raises."""
    if not os.path.exists(path):
        return None
    try:
        data = jsonstore.load(path, strict=True)
    except (OSError, ValueError) as e:
        raise RoomConfigError(f"the seat registry {path} will not read ({e}). It is not reseeded from room.toml, which "
                              "would silently revert every seat change since; repair the file or move it aside") from e
    rows = data.get("chairs")
    if not isinstance(rows, dict):
        raise RoomConfigError(f"the seat registry {path} has no chairs table")
    return rows


def _save(path, chairs, seeded=None):
    """Write the registry, preserving an existing legacy migration marker without using it to seed permissions."""
    seeded = seeded or jsonstore.load(path).get(SEEDED_KEY)
    jsonstore.write_atomic(path, {"chairs": {k: roomconfig.chair_row(c) for k, c in chairs.items()},
                                  **({SEEDED_KEY: seeded} if seeded else {})})


def limits_path(seats_path=None):
    """The role limits file beside the seat registry: config.ROLE_LIMITS for the room's own, a sibling for a test's."""
    return str(config.ROLE_LIMITS if seats_path is None else os.path.join(os.path.dirname(str(seats_path)),
                                                                           "role_limits.json"))


def _limits(path):
    """-> (the live role limits, the roles seeded now). A missing file, or a role it lacks, takes config's default and
    is written once (oc#182). A file that will not read stops the boot, as the registry does: reseeding over it would
    silently revert the owner's numbers."""
    rows, data = {}, {}
    if os.path.exists(path):
        try:
            data = jsonstore.load(path, strict=True)
        except (OSError, ValueError) as e:
            raise RoomConfigError(f"the role limits {path} will not read ({e}); repair the file or move it aside") from e
        rows = data.get("roles") if isinstance(data, dict) else None
        if not isinstance(rows, dict):
            raise RoomConfigError(f"the role limits {path} has no roles table")
    try:
        table = {roomconfig.role_key(r): roomconfig.check_limits(r, v) for r, v in rows.items()}   # a saved QC row is QCA's
        minutes = roomconfig.check_idle_minutes(data.get("idle_stop_minutes", roomconfig.IDLE_STOP_MINUTES))
    except RoomConfigError as e:
        raise RoomConfigError(f"the role limits {path}: {e}") from e
    seeded = sorted(set(roomconfig.default_limits()) - set(table))
    if seeded or set(rows) != set(table) or "idle_stop_minutes" not in data:
        table = {**roomconfig.default_limits(), **table}
        jsonstore.write_atomic(path, {**data, "roles": table, "idle_stop_minutes": minutes})
    return table, seeded


def _reconcile(path, rows):
    """oc#264: a live OC replacement writes the target into the registry (`_save`) and then the seating record; a crash
    between the two leaves the new vendor in the registry beside the old vendor's seating row. Occupancy writes
    `promotion` {generation, old, target} on that row first, so here, BEFORE any adapter is built from the registry, a row
    whose generation has not reached the promotion's puts `old` back and clears the intent. A committed one (the record
    landed, so `promotion` is gone) needs nothing. -> (rows, the boot note's clause)."""
    spath = os.path.join(os.path.dirname(path), "seating.json")
    if not rows or not os.path.exists(spath):
        return rows, ""
    try:
        seating = jsonstore.load(spath, strict=True)
    except (OSError, ValueError) as e:
        raise RoomConfigError(f"the seating record {spath} will not read ({e}); a promotion's recovery point is in it, so "
                              "repair the file or move it aside") from e
    undone, pending = [], [c for c, r in seating.items() if isinstance(r, dict) and r.get("promotion")]
    if not pending:
        return rows, ""
    for chair in pending:
        p = seating[chair].pop("promotion")
        if generation_of(seating[chair]) < (p.get("generation") or 0) and chair in rows and isinstance(p.get("old"), dict):
            rows = {**rows, chair: p["old"]}
            undone.append(f"{chair} (generation {p['generation']})")
    data = jsonstore.load(path)
    data["chairs"] = rows
    jsonstore.write_atomic(path, data)             # the registry first: a crash before the next write replays idempotently
    jsonstore.write_atomic(spath, seating)
    return rows, (f"; an unfinished OC promotion was rolled back for {', '.join(undone)}" if undone
                  else "; a committed OC promotion's recovery point was cleared")


def _stew_role(path, rows):
    """P37-28b, the Steward room only: the Steward's own row holds STEW, not OC. One atomic registry write; a row already on STEW
    (or any other room) is nothing to do. -> (rows, boot note)."""
    row = rows.get(roomconfig.STEWARD_ID) if rows and steward.is_steward_room() else None
    held = row.get("roles") if isinstance(row, dict) else None
    if not isinstance(held, list) or "OC" not in map(role_table.role_key, held):
        return rows, ""
    rows = {**rows, roomconfig.STEWARD_ID: {**row, "roles": ["STEW" if role_table.role_key(r) == "OC" else r for r in held]}}
    data = jsonstore.load(path)
    data["chairs"] = rows
    jsonstore.write_atomic(path, data)
    return rows, "; the Steward's OC role became STEW"


def boot(toml_cfg, path=None):
    """-> (the RoomConfig to publish, one line for the boot event). room.toml seeds the registry only when it is absent
    or empty; otherwise its [chairs] is ignored and any difference is named. Raises RoomConfigError, which stops the
    boot, for a registry or role limits file that will not read or a row that does not check. A chair whose hard stop
    sits at or over its model's ceiling does NOT stop it (oc room:132035): RoomConfig.limit_errors names it."""
    lpath = limits_path(path)
    path = str(path or config.SEATS)
    limits, seeded = _limits(lpath)
    toml_cfg = dataclasses.replace(toml_cfg, role_limits=limits,
                                  idle_stop_minutes=jsonstore.load(lpath, strict=True)["idle_stop_minutes"])
    lnote = f"; role limits {lpath} seeded for {', '.join(seeded)}" if seeded else ""
    renamed = chair_rename.run(path, chair_rename.ROOM if steward.is_steward_room() else config.PROJECT)   # before anything reads or seats a chair
    if renamed:
        lnote += f"; {renamed}"
    rows = _read(path)
    rows, rnote = _reconcile(path, rows)
    rows, snote = _stew_role(path, rows)
    rnote += snote
    if not rows:
        chairs = {n: dataclasses.replace(c, permissions=toml_cfg.reseed_permissions(c.permissions, (), c.roles))
                  for n, c in toml_cfg.chairs.items()}
        _refuse_limited_pair(toml_cfg, chairs)
        _save(path, chairs)
        return (dataclasses.replace(toml_cfg, chairs=chairs, registry=path),
                f"seat registry {path} seeded from room.toml ({len(toml_cfg.chairs)} chairs){lnote}")
    try:
        chairs = {name: roomconfig.parse_chair(name, row) for name, row in rows.items()}
        roomconfig.check_one_holder(chairs)
        roomconfig.check_capacity(chairs, toml_cfg.role_models)      # oc#40: what room.toml's parse holds a chair to
        _refuse_limited_pair(toml_cfg, chairs)
    except RoomConfigError as e:
        raise RoomConfigError(f"the seat registry {path}: {e}") from e
    drift = sorted(n for n in set(chairs) | set(toml_cfg.chairs) if chairs.get(n) != toml_cfg.chairs.get(n))
    note = f"seat registry {path}: {len(chairs)} chairs"
    if drift:
        note += f"; room.toml [chairs] differs on {', '.join(drift)} and is ignored (it seeds an empty registry only)"
    return dataclasses.replace(toml_cfg, chairs=chairs, registry=path), note + lnote + rnote


def scoped_holders(cfg, role):
    """The holders of `role` where its roles.toml scope counts them: room-wide for a room role, else this room's own arc."""
    return cfg.holders(role, role_table.role_scope(role, config.ROOM_ARC))


def _team_manager(cfg, by):
    """P51-4: whether `by`'s seat authority is the team-limited kind (a LEAD): manages_team and not manages_seats. OC's
    room-wide path is `manages_seats` and is never this one."""
    held = cfg.roles_of(by)
    return role_table.has_behavior(held, "manages_team") and not role_table.has_behavior(held, "manages_seats")


def _lead_scope(by, op, req, cfg):
    """P51-4, FIRST in apply, before `_with_new_seat` fills any default (revw3 PLAN 1251561 D4): a LEAD's RAW request. Refuses by
    name any op but add, a LEAD with no team, `models`/`arc`/a `team` that is not its own, and roles other than exactly ["ENG"]
    (so the ENG takes its vendor's normal role default model). -> the EFFECTIVE request: its team and its arc, built here, never
    the caller's. Any other chair's request is returned as it came. `_authorize` re-judges the PROPOSED chair after this."""
    if not _team_manager(cfg, by):
        return req
    mine = cfg.chairs[by].team
    if op != "add":
        raise SeatError(403, f"{by} (LEAD) may add, start, stop and recover ENG seats of its own team; not {op!r}")
    if not mine:
        raise SeatError(403, f"{by} holds LEAD but has no team: ask @OC to assign one before seating")
    sent = sorted(set(req) & {"models", "arc"})
    if sent:
        raise SeatError(403, f"{by} (LEAD) may not set {sent} on an add: the seat takes its vendor's normal model and joins your arc")
    roles = req.get("roles")
    if not (isinstance(roles, list) and len(roles) == 1 and isinstance(roles[0], str) and roomconfig.role_key(roles[0]) == "ENG"):
        raise SeatError(403, f"{by} (LEAD) may add only an ENG seat (roles [\"ENG\"]), got {roles!r}")
    if req.get("team", mine) != mine:
        raise SeatError(403, f"{by} (LEAD) may seat only into its own team {mine!r}, not {req['team']!r}")
    return {**req, "team": mine, "arc": cfg.arc_of(by)}


def _authorize_team(by, name, cfg, op, target, target_arc):
    """P51-4: a LEAD adds, starts, stops and recovers ENG seats of its OWN team on its OWN arc, judged on `target`, the proposed
    chair of an add or the registry's current chair at a start, stop or recover (guard() runs this again at the transition)."""
    me = cfg.chairs[by]
    if op not in LEAD_OPS:
        raise SeatError(403, f"{by} (LEAD) may add, start, stop and recover ENG seats of its own team; not {op!r}")
    if not me.team:
        raise SeatError(403, f"{by} holds LEAD but has no team: ask @OC to assign one before seating")
    if name == by:
        raise SeatError(403, f"{by} may not change its own seat")
    if target is None or tuple(map(roomconfig.role_key, target.roles)) != ("ENG",):
        raise SeatError(403, f"{by} (LEAD) manages ENG seats only; {name} is not one")
    if target.team != me.team:
        raise SeatError(403, f"{name} is not on team {me.team!r}: a LEAD manages its own team's seats only")
    if target_arc != cfg.arc_of(by):
        raise SeatError(403, f"{by} manages seats on {cfg.arc_of(by)} only; {name} is on {target_arc or 'no known arc'}")


def _authorize(by, name, touched, cfg, op=None, *, target_arc, target=None):
    """`target_arc`: the arc of the seat acted on (an add: the resulting seat's; a relay name: the room's). An OC manages only
    its own arc's seats; an unknown arc on either side refuses. `target` (P51-4): the Chair acted on, which a LEAD's team-limited
    branch judges; an OC's does not read it."""
    if by == JAKE:
        return
    if by == STEWARD:           # P37-19: vendor and models of a seat holding a Steward role; P37-21: start, stop, recover of any managed seat; this room's arc
        steward_role = bool(set(map(roomconfig.role_key, cfg.roles_of(name))) & {*STEWARD_ROLES, *role_table.OWNER_ROLES})
        if target_arc != config.ROOM_ARC or not (op in STEWARD_LIFECYCLE or (op in STEWARD_OPS and steward_role)):
            raise SeatError(403, f"the Steward may start, stop or recover a seat, rename a vacant never-started one, and change the vendor or models of a "
                                 f"{'/'.join(STEWARD_ROLES)} seat, on this room's arc; not {op!r} on {name}")
        return
    if op in JAKE_ONLY:
        raise SeatError(403, f"{op} is the owner's alone, from the cockpit: no chair may set it")
    if _team_manager(cfg, by):
        return _authorize_team(by, name, cfg, op, target, target_arc)
    if not role_table.has_behavior(cfg.roles_of(by), "manages_seats"):
        raise SeatError(403, f"{by} holds no OC: seats are managed from the cockpit or by an OC chair's room tool")
    mine = cfg.arc_of(by)
    if mine is None or target_arc is None or mine != target_arc:
        raise SeatError(403, f"{by} manages seats on {mine or 'no arc'} only; {name} is on {target_arc or 'no known arc'}")
    if name == by:
        raise SeatError(403, f"{by} may not change its own seat; the cockpit can")
    managed = role_table.with_behavior("managed_by_manager")
    beyond = sorted(set(map(roomconfig.role_key, touched)) - set(managed))
    if beyond:
        raise SeatError(403, f"{beyond} is granted, revoked or removed only from the cockpit (the owner, room:13161); a room "
                             f"tool manages {list(managed)}")


def _check(cfg, chairs, name=None, added=False, teams=None):
    """The room-wide rules on the chair set a change would leave: it keeps an OC, one DESK holder at most, every
    chair's model resolves and fits its window (oc#40, the same check startup runs; oc room:27523), and the changed
    chair `name`'s hard stop sits under its model's ceiling (oc#182). `added`: `name` is a new seat, so a second OC on
    its arc is refused by naming the arc's current holder, not the candidate. `teams` (apply passes the team record):
    the team membership rule over the same chair set (roomconfig.check_teams)."""
    if teams is not None:
        try:
            roomconfig.check_teams(chairs, teams)
        except RoomConfigError as e:
            raise SeatError(409, str(e)) from e
    if (any(role_table.has_behavior(c.roles, "manages_seats") for c in cfg.chairs.values())
            and not any(role_table.has_behavior(c.roles, "manages_seats") for c in chairs.values())):
        raise SeatError(409, "that would leave the room with no OC; the last OC stays")
    try:
        roomconfig.check_one_holder(chairs)
    except RoomConfigError as e:
        new = chairs.get(name) if added else None
        held = cfg.holders("OC", new.arc or config.ROOM_ARC) if new and role_table.is_owner(new.roles) else ()
        if held:
            raise SeatError(409, f"This arc already has its OC ({', '.join(held)}). Use that seat: Start fresh for a new "
                                 "session, or Switch to change vendor when available.") from e
        raise SeatError(409, f"{e}; revoke it from its holder first") from e
    try:
        roomconfig.check_capacity(chairs, cfg.role_models)
    except RoomConfigError as e:
        raise SeatError(400, str(e)) from e
    over = dataclasses.replace(cfg, chairs=chairs).limit_errors([name] if name in chairs else [])
    if over:
        raise SeatError(400, f"{over[0]}; lower its role's hard stop in Settings > Roles first")


def _same_vendor_pairs(cfg, chairs):
    """The (REV seat, OC seat) pairs on one arc that run on one vendor; in LIMITED review mode (catalog.review_mode, P49-8) only those that
    also run one underlying model (catalog.base_of)."""
    view, limited = dataclasses.replace(cfg, chairs=chairs), catalog.review_mode() == "limited"
    return {(r, o) for r, rc in chairs.items() if "REV" in rc.roles
            for o, oc in chairs.items()
            if o != r and role_table.is_owner(oc.roles) and oc.vendor == rc.vendor and (oc.arc or config.ROOM_ARC) == (rc.arc or config.ROOM_ARC)
            and (not limited or catalog.base_of(rc.vendor, view.model_of(r)) == catalog.base_of(oc.vendor, view.model_of(o)))}


def _decorrelated(cfg, chairs, by):
    """A REV review is a cross-model check: a change that CREATES a same-vendor REV/OC pair is refused unless it is the owner's. In LIMITED
    review mode the pair is same vendor AND same underlying model, and it is refused even for the owner (REV 1067217, owner 1067024).
    A pair the room already has is not re-blocked by an unrelated change."""
    limited = catalog.review_mode() == "limited"
    made = sorted(_same_vendor_pairs(cfg, chairs) - _same_vendor_pairs(cfg, cfg.chairs)) if by != JAKE or limited else ()
    if made:
        rev, oc = made[0]
        if limited:
            model = dataclasses.replace(cfg, chairs=chairs).model_of(rev)
            raise SeatError(409, f"{rev} (REV) and {oc} (OC) would both run on {catalog.base_of(chairs[rev].vendor, model)}: LIMITED review "
                                 "(no default Codex build is pinned) needs the reviewer on a different underlying model")
        raise SeatError(409, f"{rev} (REV) and {oc} (OC) would both run on {chairs[rev].vendor}: the review is a cross-model "
                             "check, so only the owner sets that from the cockpit")


def _refuse_limited_pair(cfg, chairs):
    """P49-8: _decorrelated only judges a change, and a room.toml role model or a registry row can make a pair no change made. In LIMITED
    review mode a REV and an OC on one underlying model stop the boot, by name, whether the registry is read or seeded. Nothing here
    runs in full mode, and no model is substituted: the room is down, so the owner repairs it offline."""
    pairs = sorted(_same_vendor_pairs(cfg, chairs)) if catalog.review_mode() == "limited" else ()
    if pairs:
        rev, oc = pairs[0]
        base = catalog.base_of(chairs[rev].vendor, dataclasses.replace(cfg, chairs=chairs).model_of(rev))
        pinned = [n for n in (rev, oc) if chairs[n].models.get(chairs[n].vendor)]
        raise RoomConfigError(f"{rev} (REV) and {oc} (OC) both run on {base}: LIMITED review (no default Codex build is pinned) needs the "
                              "reviewer on a different underlying model. Set a different effective model for one of them in room.toml "
                              "or in its stored seat registry row, then start the room"
                              + (f" (a chair's own model outranks its role's; {' and '.join(pinned)} set one)" if pinned else ""))


class Seats:
    def __init__(self, occupancy, adapters, make_adapter, drop_adapter, record, errors=None, path=None,
                 arcs_changed=None, close_mail=None, guest_names=None, directed_mail=None):
        self.occupancy = occupancy            # its per-chair lock (spawn's), and what vacant means
        self.adapters = adapters              # chair -> adapter: the ONE dict the roster, occupancy and server share
        self.make_adapter = make_adapter      # (name, Chair) -> its adapter, wired as a boot-time one is (__main__)
        self.drop_adapter = drop_adapter      # (name, Chair) -> None: the vendor's side of a seat that is gone
        self.record = record                  # (to, body, meta) -> the log row
        self.errors = errors or (lambda name, value: None)      # store.set_error
        self.arcs_changed = arcs_changed or (lambda: None)
        self.close_mail = close_mail
        self.directed_mail = directed_mail    # (name) -> the ids of unread mail addressed to the seat; a rename needs none
        self.guest_names = guest_names or (lambda: ())
        self.limits_path = limits_path(path)
        self.huddle_path = None if path is None else os.path.join(os.path.dirname(str(path)), "huddle.json")
        self.path = str(path or config.SEATS)
        self.decls_path = None           # the relay declarations file; None is config.DECLS_PATH (a test sets its own)
        self._lock = threading.Lock()
        self.origin = None               # the server's actual bound origin, set after make_server

    def lifecycle(self, by, op, req):
        """OC's start/stop of an existing managed seat. The target lock checks authority at the transition;
        the registry lock is never held across a slow vendor spawn or asynchronous stop."""
        fields = {"start": {"name"}, "stop": {"name", "generation", "force"}, "recover": {"name", "generation", "action"},
                  "busy": {"name", "generation", "busy"},
                  "cancel_handoff": {"name"}}
        if op not in fields:
            raise SeatError(400, f"lifecycle op must be start, stop, recover, busy or cancel_handoff, got {op!r}")
        if op == "start" and by == STEWARD:      # P37-21: the Steward may ask for a resume and a one-spawn terminal; the OC tool keeps neither
            fields["start"] = {"name", "resume", "terminal"}
        if not isinstance(req, dict):
            raise SeatError(400, f"{op} takes {sorted(fields[op])}")
        if extra := sorted(set(req) - fields[op]):
            raise SeatError(400, f"{op} takes {sorted(fields[op])}; unsupported keys {extra}")
        if any(type(req.get(k, False)) is not bool for k in ("resume", "terminal")):
            raise SeatError(400, "start resume and terminal must be true or false")
        name = req.get("name")
        if not isinstance(name, str) or not name:
            raise SeatError(400, f"{op} needs name, a seat's name")
        if by == JAKE:
            raise SeatError(403, "start and stop from the room tool require an OC chair")
        if op == "recover" and req.get("action") not in ("fresh", "resume"):
            raise SeatError(400, "recover needs action, fresh or resume")
        if op in ("stop", "recover", "busy"):
            if type(req.get("generation")) is not int:
                raise SeatError(400, f"{op} needs generation, an integer observed for this occupant")
        if op == "stop":
            if type(req.get("force", False)) is not bool:
                raise SeatError(400, "stop force must be true or false")
        if req.get("force") and _team_manager(roomconfig.current(), by):
            raise SeatError(403, f"{by} (LEAD) may not force a stop: stop at a safe seam, or ask @OC")
        def guard():
            cfg = roomconfig.current()
            chair = self._seat(name, cfg)
            _authorize(by, name, chair.roles, cfg, op, target_arc=chair.arc or config.ROOM_ARC, target=chair)
        guard()
        if op == "busy":
            if type(req.get("busy")) is not bool:
                raise SeatError(400, "busy needs busy: true or false")
            with _as_seat_error(), self.occupancy.current_ref(name, req["generation"], "mark busy"):
                guard()
                cfg = roomconfig.current()
                mark = {"generation": req["generation"], "busy": req["busy"], "by": by,
                        "team": cfg.chairs[by].team}
                row = self.occupancy.seating.update(name, idle_busy=mark)
                stored = row["idle_busy"]
                event = self.record(["room"], f"{by} marked {name} idle exemption {req['busy']}",
                                    {"event": "seat_busy", "seat": name, "chair": name, **stored})
                return {"op": op, "seat": name, "idle_busy": stored, "event": event["id"]}
        if op == "cancel_handoff":
            return self._cancel_handoff(by, name, guard)
        with _as_seat_error():
            if op == "recover":
                if self.origin is None:
                    raise SeatError(503, "seat recover has no server origin yet")
                echo = self.occupancy.recover(name, req["generation"], req["action"], self.origin, by=by, guard=guard)
                return {"op": op, "seat": name, "by": by, "generation": echo["generation"], "spawn": echo}
            if op == "start":
                if self.origin is None:
                    raise SeatError(503, "seat start has no server origin yet")
                extra = {k: True for k in ("resume", "terminal") if req.get(k)}      # only what the Steward asked for: the OC tool's call is unchanged
                echo = self.occupancy.spawn(name, self.origin, by=by, vacant_only=True, guard=guard, **extra)
                return {"op": op, "seat": name, "by": by, "generation": echo["generation"], "spawn": echo}
            out = self.occupancy.stop(name, req["generation"], why=f"stopped by {by} via room seat tool",
                                      idle_only=not req.get("force", False), protect_handoff=True,
                                      exact_current=True, guard=guard)
            if getattr(self, "requests", None) is not None:
                self.requests.clear_hold(name, "chair stopped")
            return {"op": op, "seat": name, "by": by, **out}

    def _cancel_handoff(self, by, name, guard):
        """OC's `seat cancel_handoff` (orch#44): withdraw the seat's handoff request that has not activated, else stop its
        candidate. The authority is re-run and the candidate looked at under the chair's lock, so an activation cannot
        remove the candidate between the check and occupancy.cancel, whose fallback would close an open lease: that stays
        the owner's, so occupancy.cancel is never called without a candidate."""
        reqs = getattr(self, "requests", None)
        if reqs is None:
            raise SeatError(503, "cancel_handoff: the request service is not connected")
        with _as_seat_error(), self.occupancy.chair_lock(name):
            guard()
            cancelled = reqs.cancel(name, by=by)
            if cancelled is None:
                cand = self.occupancy.ref(name, "candidate")
                if cand is None:
                    raise SeatError(409, f"{name} has no handoff request or candidate to cancel")
                cancelled = {"cancelled_candidate": cand.generation, **self.occupancy.cancel(name)}
            return {"op": "cancel_handoff", "seat": name, "by": by, **cancelled}

    def apply(self, by, op, req):
        """One seat change by principal `by` ("jake", or the calling chair's own name). -> the echo. Raises SeatError."""
        if op not in OPS:
            raise SeatError(400, f"op must be one of {list(OPS)}, got {op!r}")
        if not isinstance(req, dict):
            raise SeatError(400, f"{op} takes an object {{{', '.join(OPS[op])}}}")
        extra = sorted(set(req) - set(OPS[op]))
        if extra:
            raise SeatError(400, f"{op} does not take {extra}; it takes {list(OPS[op])}")
        name = req.get("name")
        if (name is not None or op != "add") and (not isinstance(name, str) or not name):
            raise SeatError(400, f"{op} needs a nonempty seat name when supplied")
        if "at_boot" in req and type(req["at_boot"]) is not bool:
            raise SeatError(400, f"at_boot is true or false, got {req['at_boot']!r}")
        if op == "restore" or (op == "remove" and name not in roomconfig.current().chairs):
            return self._relay_hide(by, op, name)       # oc#222: a relay participant, never a managed seat
        visibility_error, made, next_adapter, renamed_from, folder_left = None, None, None, None, None
        removal_progress, closed_unread = [], []
        lock = (self.occupancy.chair_lock(name) if self.occupancy is not None and name is not None
                else contextlib.nullcontext())
        # The chair's lock FIRST, then the registry's: the promotion holds the chair lock and takes the registry's in
        # publish_target, so the reverse order here deadlocked it until its wait ran out (oc#264 f-r, seatreg F1).
        with lock, self._lock:
            cfg = roomconfig.current()
            req = _lead_scope(by, op, req, cfg)           # P51-4: a LEAD's raw request, before any default is filled
            if op == "add":
                req = _with_new_seat(req, cfg)
                if name is None:
                    name = _next_name(req, cfg, self._guest_names())
            if op == "rename" and req.get("at_boot"):
                return self._queue_rename(by, name, req, cfg)
            before = cfg.chairs.get(name)
            seating = getattr(self.occupancy, "seating", None)
            terminal_codex_thread = ((seating.last(name) or {}).get("session_id")
                                     if op in ("remove", "vendor") and before is not None
                                     and before.vendor == "codex" and seating is not None else None)
            chairs, chair, touched = getattr(self, "_" + op)(name, req, cfg, **({"by": by} if op == "vendor" else {}))
            target = chair if op == "add" else before          # an add is judged on the seat it would create
            _authorize(by, name, touched, cfg, op, target_arc=target and (target.arc or config.ROOM_ARC), target=target)
            if op in ("add", "vendor", "roles", "models"):
                _decorrelated(cfg, chairs, by)
            _check(cfg, chairs, name if op in ("add", "vendor", "roles", "models") else None, op == "add",   # what moves a chair's limits
                   teams=self._team_rows())
            if op == "roles" and chair.roles[:1] != before.roles[:1]:
                raise SeatError(400, f"{name}'s first role, {before.roles[0] if before.roles else 'none'}, is in its name "
                                     "and cannot change; only the roles after it can. Add a new seat for another role")
            chrome_roots, chrome = (), None
            if op == "remove" and self.close_mail is not None:
                reqs = getattr(self, "requests", None)
                if reqs is None:
                    raise SeatError(503, f"{name} not removed: request service is not connected")
                pending = [r for r in reqs.open_for(name) if r["kind"] in ("handoff", "lifecycle")]
                if pending:
                    raise SeatError(409, f"{name} not removed: open handoff/lifecycle request "
                                         f"{', '.join(r['id'] for r in pending)}")
            if op == "remove" and self.occupancy is not None:
                try:
                    chrome_roots = chrome_sweep.roots_of(name)       # before the seat is vacated: the bindings as they stand
                except Exception as e:                  # noqa: BLE001 — the removal goes on; the sweep is named as skipped
                    chrome = {"skipped_why": f"worktree bindings unreadable: {type(e).__name__}: {e}"}
                # after authority: a credential nobody holds is no reason
                self._vacate(name, "removed", "Stop it first, or pass its observed generation to release a proven-dead occupant",
                             req.get("generation"))
            if op == "remove" and self.close_mail is not None:
                removal_progress.append("vacated")
                step = "fresh seating"
                try:
                    if self.occupancy.seating.last(name):
                        self.occupancy.seating.update(name, fresh_required=True)
                    removal_progress.append(step)
                    step = "handoff hold"
                    self.requests.clear_hold(name, "chair removed")
                    removal_progress.append(step)
                    step = "title"
                    titles.set_title(name, "", path=os.path.join(os.path.dirname(self.path), "chair_titles.json"))
                    removal_progress.append(step)
                    step = "direct mail"
                    closed_unread = self.close_mail(name, cfg.arc_of(name))
                    removal_progress.append(step)
                except Exception as e:
                    raise SeatError(500, f"{name} not removed: {step} failed ({type(e).__name__}: {e}); "
                                         f"completed {removal_progress}; closed ids {closed_unread}; "
                                         "applied cleanup remains") from e
            if op == "add":
                made = self._build(name, chair)
            if op == "rename":
                self._unspawned(name)           # after authority, as a remove's vacancy is
                self._unspawned(req["to"], target=True)
                made = self._build(req["to"], chair)
            if op == "vendor":
                self._vacate_for_vendor(name, req.get("generation"))
                try:
                    next_adapter = self.make_adapter(name, chair)
                except Exception as e:
                    raise SeatError(500, f"{name} vendor adapter could not be built: {e}; the seat is vacant on its old vendor, fresh start only, retry") from e
            try:
                _save(self.path, chairs)
            except OSError as e:
                left = (self._unbuild(name, chair, made) if op == "add"
                        else self._unbuild(req["to"], chair, made) if op == "rename" else "")
                if op == "vendor":
                    self.drop_adapter(name, chair)
                what = ("the seat stays, but its kept pane, if it had one, is already stopped" if op == "remove"
                        else "its old vendor's panes are already stopped and its seating row needs a fresh start; the "
                             "registry still names the old vendor" if op == "vendor"
                        else f"nothing changed{left}")
                if removal_progress:
                    what += f"; step registry save; completed {removal_progress}; closed ids {closed_unread}; applied cleanup remains"
                raise SeatError(500, f"the seat registry was not written ({e}); {what}") from e
            roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs))
            if op == "vendor":
                self.adapters[name] = next_adapter
                self.drop_adapter(name, before)
            self.errors("role_limits", "; ".join(roomconfig.current().limit_errors()) or None)
            if op == "add" and chair.arc in hidden_arcs.load():
                try:
                    hidden_arcs.set_hidden(chair.arc, False)
                    self.arcs_changed()
                except OSError as e:
                    visibility_error = f"seat added, but {chair.arc} could not be restored: {e}"
            if op == "rename":
                renamed_from, name = name, req["to"]
                self._unbuild(renamed_from, before)
                if before.workspace is None:     # a never-started seat's old folder, if an add made one, is empty: take it away
                    old_home = config.CHAIRS_ROOT / renamed_from
                    for folder in (old_home / "work", old_home):
                        try:
                            folder.rmdir()
                        except FileNotFoundError:
                            pass                 # a seeded seat never had one: nothing was left behind
                        except OSError as e:
                            folder_left = f"{old_home} was left behind ({e})"
                            break
            if op == "remove":
                self._unbuild(name, chair)
                try:
                    huddle.drop(name, self.huddle_path)
                except OSError:
                    pass            # the seat is gone either way; the huddle's next save drops a dead member itself
        if op == "remove" and chrome is None and chrome_roots:
            # After the save (a failed one raised above: a seat that stays keeps its test Chromes) and OUTSIDE both locks:
            # the sweep's CIM query can run 60 s, and held here it blocked every seat op and failed an OC promotion.
            try:
                chrome = chrome_sweep.sweep(chrome_roots)
            except Exception as e:                  # noqa: BLE001 — the seat is gone either way; say the sweep did not run
                chrome = {"skipped_why": f"{type(e).__name__}: {e}"}
        if terminal_codex_thread:
            self.occupancy.archive_terminal(name, terminal_codex_thread, later=False)
        echo ={"op": op, "seat": name, "by": by, "chair": roomconfig.chair_row(chair) if op != "remove" else None,
                **({"visibility_error": visibility_error} if visibility_error else {}), **({"chrome": chrome} if chrome else {}),
                **({"renamed_from": renamed_from} if renamed_from else {}), **({"folder_left": folder_left} if folder_left else {})}
        if op == "remove" and self.close_mail is not None:
            echo["closed_unread"] = closed_unread
        body = {"add": f"seat {name} added by {by}: {chair.vendor}, roles {list(chair.roles) or 'none'}",
                "remove": f"seat {name} removed by {by}",
                "rename": f"seat {renamed_from} renamed to {name} by {by}, every other field kept",
                "vendor": f"seat {name}'s vendor set to {chair.vendor} by {by}; its next start is fresh",
                "roles": f"seat {name}'s roles set by {by}: {list(chair.roles) or 'none'}",
                "models": f"seat {name}'s models set by {by}: {dict(chair.models) or 'the defaults'}",
                "remote_control": f"seat {name}'s Remote Control set {'on' if chair.remote_control else 'off'} by {by}, "
                                  f"for its next launch; a running occupant is unchanged",
                "mods": f"seat {name}'s room-receipts mod set {'on' if chair.mods else 'off'} by {by}, for its next launch; "
                        f"a running occupant is unchanged",
                "mail": f"seat {name}'s mail mode set to {chair.mail} by {by}, for its next launch; a running occupant keeps "
                        f"the mode it launched with",
                "stream": f"seat {name}'s stream mode (Wake C) set {'on' if chair.stream else 'off'} by {by}; it takes effect "
                          f"at the next room restart, when the seat's adapter is built, and a running occupant is unchanged",
                "team": f"seat {name}'s team set to {chair.team or 'none'} by {by}; team mail resolves at read, so it "
                        f"takes effect on the next read",
                "permission": f"seat {name}'s permission {req.get('permission')} "
                              f"{'granted' if req.get('enabled') else 'revoked'} by {by}; its next tool call is judged "
                              f"with it {'held' if req.get('enabled') else 'gone'}"}[op]
        meta = {"event": EVENTS[op], "seat": name, "by": by, "chair": echo["chair"]}
        if op == "remove" and self.close_mail is not None:
            meta["closed_unread"] = closed_unread
        if chrome:
            meta["chrome"] = chrome
            stopped = len(chrome.get("stopped", ()))
            problems = len(chrome.get("failed", ())) or chrome.get("skipped_why")
            body += f"; test Chromes on its worktrees: {stopped} stopped" + (f", NOT all stopped ({problems})" if problems else "")
        if op == "rename":
            meta.update(old=renamed_from, new=name)
        if op == "remote_control":
            meta.update(old=before.remote_control, new=chair.remote_control)
        if op == "mods":
            meta.update(old=before.mods, new=chair.mods)
        if op == "mail":
            meta.update(old=before.mail, new=chair.mail)
        if op == "stream":
            meta.update(old=before.stream, new=chair.stream)
        if op == "team":
            meta.update(old=before.team, new=chair.team)
        if op == "permission":
            meta.update(permission=req.get("permission"), old=list(before.permissions), new=list(chair.permissions))
        if op == "vendor":
            meta.update(old=before.vendor, new=chair.vendor)
        try:
            ev = self.record([name] if op in ("roles", "models", "remote_control", "permission", "mods", "mail", "stream", "team") else ["room"],
                             body, meta)
            echo["event"] = ev["id"]
            self.errors("seats", None)
        except Exception as e:                  # noqa: BLE001 — the change is persisted and live; only its log row failed
            echo["audit_error"] = f"the change is made, but its log row failed: {type(e).__name__}: {e}"
            self.errors("seats", f"{name} {op}: {echo['audit_error']}")
        return echo

    def seat_missing(self, role, req, by):
        """P23-5: the seat to start for a required role the Steward asks for (steward_seat.py checks and records the ask).
        -> ("start", the first holder by name) when every holder is vacant, or ("add", a new seat) when there is none,
        added from `req` as `add` adds one. Raises SeatError 409 when any holder is not vacant: nothing is stopped, removed
        or re-roled. Only the registry lock is taken, as an add with no name takes it; the caller spawns after it."""
        with self._lock:
            cfg = roomconfig.current()
            held = scoped_holders(cfg, role)
            busy = [h for h in held if self.occupancy.vacancy(h)]
            if busy:
                raise SeatError(409, f"occupied: {role} is held by {', '.join(busy)}, which is not vacant")
            if held:
                return "start", held[0]
            req = _with_new_seat(req, cfg)
            name = _next_name(req, cfg, self._guest_names())
            chairs, chair, _ = self._add(name, req, cfg)
            _check(cfg, chairs, name, added=True)
            _decorrelated(cfg, chairs, by)          # P37-19: a Steward vendor pick never makes a REV and an OC one vendor
            made = self._build(name, chair)
            try:
                _save(self.path, chairs)
            except OSError as e:
                raise SeatError(500, f"the seat registry was not written ({e}); nothing changed"
                                     f"{self._unbuild(name, chair, made)}") from e
            roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs))
            self.errors("role_limits", "; ".join(roomconfig.current().limit_errors()) or None)
        try:
            self.record(["room"], f"seat {name} added by {by}: {chair.vendor}, roles {list(chair.roles)}",
                        {"event": EVENTS["add"], "seat": name, "by": by, "chair": roomconfig.chair_row(chair)})
            self.errors("seats", None)
        except Exception as e:                  # noqa: BLE001 — the seat is persisted and live; only its log row failed
            self.errors("seats", f"{name} add: the change is made, but its log row failed: {type(e).__name__}: {e}")
        return "add", name

    def _declaration(self, name):
        """-> (arc, instance) of the newest declaration of relay instance `name` on this room's arc or on none, else None."""
        try:
            decls = roster.load_declarations(self.decls_path)
        except FileNotFoundError:
            return None                      # no declarations file: nobody is declared, so the name is no participant
        except (OSError, ValueError) as e:
            raise SeatError(500, f"{name} was not changed: the relay declarations will not read ({e})") from e
        rows = [d for d in decls.values() if d["instance"] == name and d["arc"] in (config.ROOM_ARC, None)]
        top = max(rows, key=lambda d: d["declared_utc"], default=None)
        return None if top is None else (top["arc"], top["instance"])

    def _relay_hide(self, by, op, name):
        """oc#222: `remove` of a name that is no managed seat hides a declared relay participant, and `restore` lifts it.
        Presentation state only (hidden_seats): its declaration, relay files and history stay, and undeclare stays denied.
        An undeclared name is refused 404, so a typo hides nothing. -> the echo. Raises SeatError."""
        with self._lock:
            cfg = roomconfig.current()
            _authorize(by, name, (), cfg, op, target_arc=config.ROOM_ARC)      # a relay participant is declared on the room's arc or none
            if name in cfg.chairs:
                raise SeatError(409, f"{name} is a managed seat; restore applies to a removed relay participant only")
            declared, gone = self._declaration(name), name in hidden_seats.load()
            if op == "remove":
                if declared is None:
                    raise SeatError(404, f"{name} is not a seat or a declared relay participant; the seats are "
                                         f"{sorted(cfg.chairs)}")
                if gone:
                    raise SeatError(409, f"{name} is already removed from the room roster")
            elif not gone:
                raise SeatError(404, f"{name} is not removed from the roster; nothing to restore")
            try:
                hidden_seats.set_hidden(name, op == "remove")
            except OSError as e:
                raise SeatError(500, f"{name} was not changed: the hidden-seats file was not written ({e})") from e
        arc, instance = declared or (None, name)
        who = f"relay participant {instance} (declared arc {arc or 'none'})"
        said = ("removed from room roster; relay declaration/history remain" if op == "remove"
                else "restored to the room roster")
        echo = {"op": op, "seat": name, "by": by, "kind": "relay", "hidden": op == "remove", "arc": arc,
                "instance": instance, "chair": None, "note": said}
        meta = {"event": EVENTS[op], "seat": name, "by": by, "chair": None, "kind": "relay", "arc": arc,
                "instance": instance}
        try:
            echo["event"] = self.record(["room"], f"{who} {said} by {by}", meta)["id"]
        except Exception as e:                  # noqa: BLE001 — the change is made and live; only its log row failed
            echo["audit_error"] = f"the change is made, but its log row failed: {type(e).__name__}: {e}"
            self.errors("seats", f"{name} {op}: {echo['audit_error']}")
        return echo

    def set_limits(self, by, role, req):
        """The owner's live edit of one role's limits (oc#182, note room:131904): the whole set checked (0 < seam < handoff <
        hard, and every chair holding the role under its model's ceiling), then persisted, published and audited with
        its old and new values (oc room:131965). -> the echo. Raises SeatError; nothing changes on a refusal."""
        if by != JAKE:
            raise SeatError(403, "a role's limits are the owner's alone, from Settings > Roles (oc room:132035)")
        role = roomconfig.role_key(role)
        with self._lock:
            cfg = roomconfig.current()
            try:
                new = roomconfig.check_limits(role, req)
            except RoomConfigError as e:
                raise SeatError(400, str(e)) from e
            table = dict(cfg.role_limits or roomconfig.default_limits())
            old, table[role] = table.get(role), new
            after = dataclasses.replace(cfg, role_limits=table)
            over = after.limit_errors(cfg.holders(role, "*"))
            if over:
                raise SeatError(400, f"{role}'s limits were not set: {'; '.join(over)}")
            try:
                data = jsonstore.load(self.limits_path, strict=True)
                jsonstore.write_atomic(self.limits_path, {**data, "roles": table})
            except OSError as e:
                raise SeatError(500, f"the role limits were not written ({e}); nothing changed") from e
            roomconfig.freeze(after)
            self.errors("role_limits", "; ".join(after.limit_errors()) or None)
        echo = {"role": role, "by": by, "old": old, "new": new}
        body = (f"{role}'s limits set by {by}: seam {new['seam'] // 1000}k, handoff {new['handoff'] // 1000}k, hard stop "
                f"{new['hard'] // 1000}k" + (f" (was {old['seam'] // 1000}k, {old['handoff'] // 1000}k, "
                                             f"{old['hard'] // 1000}k)" if old else ""))
        try:
            echo["event"] = self.record(["room"], body, {"event": "role_limits", **echo})["id"]
        except Exception as e:                  # noqa: BLE001 — the change is persisted and live; only its log row failed
            echo["audit_error"] = f"the change is made, but its log row failed: {type(e).__name__}: {e}"
            self.errors("seats", f"{role} limits: {echo['audit_error']}")
        return echo

    def set_idle_minutes(self, by, req):
        """The owner's room-wide timeout, persisted and read back before it becomes live."""
        if by != JAKE:
            raise SeatError(403, "idle minutes are the owner's alone, from Settings > Roles")
        if not isinstance(req, dict) or set(req) != {"minutes"}:
            extra = sorted(set(req) - {"minutes"}) if isinstance(req, dict) else []
            raise SeatError(400, f"idle policy takes exactly minutes; unsupported keys {extra}")
        try:
            minutes = roomconfig.check_idle_minutes(req["minutes"])
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        with self._lock:
            cfg = roomconfig.current()
            try:
                data = jsonstore.load(self.limits_path, strict=True)
                jsonstore.write_atomic(self.limits_path, {**data, "idle_stop_minutes": minutes})
                stored = jsonstore.load(self.limits_path, strict=True)["idle_stop_minutes"]
                if stored != minutes:
                    raise ValueError("stored minutes differ from the requested value")
            except (OSError, ValueError, KeyError) as e:
                raise SeatError(500, f"idle policy was not confirmed ({e})") from e
            roomconfig.freeze(dataclasses.replace(cfg, idle_stop_minutes=stored))
        echo = {"minutes": stored, "old": cfg.idle_stop_minutes, "by": by}
        try:
            echo["event"] = self.record(["room"], f"Idle seats stop after {stored} minutes (set by {by})",
                                         {"event": "idle_policy", **echo})["id"]
        except Exception as e:  # saved and live; distinguish the audit failure
            echo["audit_error"] = f"{type(e).__name__}: {e}"
        return echo

    # ---- each op: -> (the chair set it leaves, the chair it concerns, the roles it touches) ----------------------------
    def _add(self, name, req, cfg):
        """The name's grammar and RESERVED are parse_chair's; lowercase is the registry's own rule (Windows casefolds)."""
        if name != name.lower():
            raise SeatError(400, f"{name!r} is not a seat name: a seat name is lowercase")
        same = [k for k in cfg.chairs if k.casefold() == name.casefold()]
        if same:
            raise SeatError(409, f"{same[0]} is already a seat")
        if name in hidden_seats.load():
            raise SeatError(409, f"{name} was removed from the room roster as a relay participant; `seat op=restore` "
                                 "first (an add never lifts it)")
        if name.casefold() in {guest.casefold() for guest in self._guest_names()}:
            raise SeatError(409, f"{name} is a live or revoked guest name; not added")
        try:
            cap = brake.max_chairs()       # oc#80: caps seat identities; lowering it stops nothing and blocks no resume
        except brake.BrakeConfigError as e:
            raise SeatError(500, f"{name} not added: {e}") from e
        if cap is not None and len(cfg.chairs) >= cap:
            raise SeatError(409, f"{name} not added: the room has {len(cfg.chairs)} seats and config.MAX_CHAIRS is {cap}; "
                                 "remove a seat or raise it")
        requested = req.get("roles")
        normalized = ([roomconfig.role_key(r) for r in requested]
                      if isinstance(requested, list) else requested)
        desk = isinstance(normalized, list) and role_table.has_behavior(normalized, "commits")
        tree = req.get("tree", "project" if desk else "own")
        if tree not in TREES:
            raise SeatError(400, f"tree must be one of {list(TREES)}, got {tree!r}")
        if desk and tree != "project":
            raise SeatError(400, f"{name} holds DESK, which commits in the project's git checkout: use tree=project, not own")
        arc = req.get("arc", config.ROOM_ARC)
        if not isinstance(arc, str) or not arcid.ARC_RE.fullmatch(arc):
            raise SeatError(400, f"arc must match {arcid.ARC_RE.pattern}, got {arc!r}")
        project = arcid.project(arc)
        if project is None:
            raise SeatError(400, f"{arc} has no Project record; create the project before seating {name}")
        row = {"vendor": req.get("vendor"), "roles": normalized,
               "workspace": project["repo_root"] if tree == "project" else None,
               "arc": arc if arc != config.ROOM_ARC else None}
        if "models" in req:
            row["models"] = req["models"]          # {vendor: id}, checked by parse_chair against the catalog (oc#40)
        if "team" in req:
            row["team"] = req["team"]              # the grammar is parse_chair's; the team's existence, arc and roles are check_teams's
        try:
            chair = roomconfig.parse_chair(name, row)
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        _check_name(name, chair)
        chair = dataclasses.replace(chair, permissions=cfg.reseed_permissions(chair.permissions, (), chair.roles))
        return {**cfg.chairs, name: chair}, chair, chair.roles

    def _rename(self, name, req, cfg):
        """orch#335: a seat that has never been started takes a new id; every other field is the same Chair, and the key keeps its
        place. The name's rules are an add's (_check_name, the casefold, relay-hidden and guest checks)."""
        old, to = self._seat(name, cfg), req.get("to")
        if not isinstance(to, str) or not to:
            raise SeatError(400, f"{name}: rename needs to, the seat's new name")
        if to == name:
            raise SeatError(400, f"{name} already has that name")
        if to != to.lower():
            raise SeatError(400, f"{to!r} is not a seat name: a seat name is lowercase")
        same = [k for k in cfg.chairs if k.casefold() == to.casefold()]
        if same:
            raise SeatError(409, f"{same[0]} is already a seat")
        if to in hidden_seats.load():
            raise SeatError(409, f"{to} was removed from the room roster as a relay participant; `seat op=restore` first")
        if to.casefold() in {guest.casefold() for guest in self._guest_names()}:
            raise SeatError(409, f"{to} is a live or revoked guest name; not renamed")
        try:
            roomconfig.parse_chair(to, roomconfig.chair_row(old))      # the id's grammar and RESERVED, as an add checks them
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        _check_name(to, old)
        if old.workspace is None and (config.CHAIRS_ROOT / to).exists():
            raise SeatError(409, f"{to} cannot be the new name: its folder {config.CHAIRS_ROOT / to} already exists (a seat used it)")
        return {(to if k == name else k): c for k, c in cfg.chairs.items()}, old, old.roles

    def _queue_rename(self, by, name, req, cfg):
        """G113 (P45-18): `rename oc -> orch at_boot=true`, the one move a STARTED seat may be asked for. Nothing changes now: after
        the checks below it writes chair_rename's marker, which the room's next boot applies (chair_rename.run), and answers `queued`,
        never `renamed`. Only another project's room: the Steward's move is automatic and tsar's OC is already orch. Every refusal
        names its reason; run under the seat's lock and the registry's."""
        old, to = self._seat(name, cfg), req.get("to")
        _authorize(by, name, old.roles, cfg, "rename", target_arc=old.arc or config.ROOM_ARC)
        if (name, to) != ("oc", roomconfig.NEW_ROOM_OC):
            raise SeatError(400, f"at_boot moves only the OC `oc` to `{roomconfig.NEW_ROOM_OC}`, not {name} to {to!r}")
        if steward.is_steward_room() or config.PROJECT == "tsar":
            raise SeatError(409, "at_boot is for another project's room: the Steward's rename is automatic and tsar's OC is already orch")
        if scoped_holders(cfg, "OC") != (name,):
            raise SeatError(409, f"{name} is not this room's sole OC; not renamed")
        self._rename(name, {"to": to}, cfg)                 # the new name's rules: grammar, casefold, hidden, guest, folder
        self._unspawned(to, target=True)                    # `orch` was never used; also proves the checks below can run
        occ = self.occupancy
        busy = occ.vacancy(name)
        if busy:
            raise SeatError(409, f"{name} not renamed: stop it first ({'; '.join(busy)})")
        if (open_ := self.requests.open_for(name)):
            raise SeatError(409, f"{name} not renamed: open request {', '.join(r['id'] for r in open_)}")
        prev = (occ.seating.last(name) or {}).get("prev") or {}
        if (prev.get("exchange") or {}).get("status") == "pending":
            raise SeatError(409, f"{name} not renamed: its handoff exchange is still pending")
        marker = os.path.join(os.path.dirname(self.path), chair_rename.MARKER)
        if os.path.exists(marker):
            raise SeatError(409, f"{name} not renamed: a chair rename is already queued ({marker})")
        try:
            jsonstore.write_atomic(marker, chair_rename.want(config.PROJECT))
        except OSError as e:
            raise SeatError(500, f"the rename marker was not written ({e}); nothing changed") from e
        echo = {"op": "rename", "seat": name, "by": by, "queued": True, "to": to}
        try:
            echo["event"] = self.record(["room"], f"seat {name} rename to {to} queued by {by}: it applies at this room's next boot",
                                        {"event": "seat_rename_queued", "seat": name, "by": by, "old": name, "new": to})["id"]
        except Exception as e:                  # noqa: BLE001 — the marker is written; only its log row failed
            echo["audit_error"] = f"the rename is queued, but its log row failed: {type(e).__name__}: {e}"
        return echo

    def _unspawned(self, name, target=False):
        """A rename moves only a seat nothing is keyed to yet: vacant, never started (no seating row), no token ever minted, no open
        request, no title or huddle seat, no unread mail addressed to it. The same test runs on the new name (`target`), so a name a
        removed seat once used never inherits its history. Every refusal names its reason; run under the seat's lock."""
        occ = self.occupancy
        if occ is None or self.directed_mail is None or getattr(self, "requests", None) is None:
            raise SeatError(503, f"{name} not renamed: this daemon cannot check that the seat was never started")
        why = occ.vacancy(name)
        if occ.seating.last(name):
            why.append("it has a seating record (it has been started)")
        if occ.chairs.minted(name):
            why.append("a token was minted for it")
        if self.requests.open_for(name):
            why.append("it has an open request")
        base = os.path.dirname(self.path)
        if titles.of(name, path=os.path.join(base, "chair_titles.json")):
            why.append("it has a title")
        if any(isinstance(r, dict) and name in r.get("members", ()) for r in jsonstore.load(self.huddle_path or huddle.PATH).values()):
            why.append("it is in the huddle")
        if self.directed_mail(name):
            why.append("mail addressed to it is unread")
        if why and target:
            raise SeatError(409, f"{name} cannot be the new name: it was used before ({'; '.join(why)})")
        if why:
            raise SeatError(409, f"{name} not renamed: only a vacant seat that was never started can be ({'; '.join(why)})")

    def _guest_names(self):
        try:
            return self.guest_names()
        except Exception as e:
            raise SeatError(503, f"seat not added: guest namespace unavailable ({type(e).__name__}: {e})") from e

    def _remove(self, name, req, cfg):
        """Vacancy is checked in apply, after authority."""
        chair = self._seat(name, cfg)
        return {k: c for k, c in cfg.chairs.items() if k != name}, chair, chair.roles

    def _roles(self, name, req, cfg):
        old = self._seat(name, cfg)
        try:
            chair = roomconfig.parse_chair(name, dict(roomconfig.chair_row(old), roles=req.get("roles")))
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        if (role_table.has_behavior(chair.roles, "commits")
                and not role_table.has_behavior(old.roles, "commits") and old.workspace is None):
            raise SeatError(400, f"{name} works in its own chair folder, where DESK cannot commit; add a new seat with "
                                 "tree=project for DESK (a running seat is not relocated)")
        chair = dataclasses.replace(chair, permissions=cfg.reseed_permissions(chair.permissions, old.roles, chair.roles))
        return {**cfg.chairs, name: chair}, chair, set(old.roles) ^ set(chair.roles)

    def target_chair(self, name, req, by=JAKE):
        """oc#264: the Chair a live OC would run after a handoff to {vendor, models}; checked, nothing changed. `by` (P37-19):
        the cockpit's owner is exempt from the REV/OC same-vendor rule as ever; the Steward's pick is refused if it would make a pair."""
        extra = sorted(set(req) - {"vendor", "models"})
        if extra:
            raise SeatError(400, f"a target takes vendor and models, not {extra}")
        cfg = roomconfig.current()
        old = self._seat(name, cfg)
        # Additive: the legacy `oc` and the Steward's primary keep their standing, and any chair HOLDING the OC role (orch in tsar)
        # joins them. A seat that merely manages seats, or holds another role, is still refused here, as server._target does too.
        if (name not in ("oc", steward.PRIMARY) and name not in cfg.holders("OC", "*")) \
                or len(old.roles) != 1 or not role_table.has_behavior(old.roles, "manages_seats"):
            raise SeatError(400, f"{name}: a live replacement applies only to a single-role OC seat (the chair that holds the OC role)")
        vendor, models = req.get("vendor"), req.get("models", {})
        if not isinstance(models, dict) or set(models) - {vendor}:
            raise SeatError(400, "models must name only the selected vendor")
        row = dict(roomconfig.chair_row(old), vendor=vendor, models=models)
        if vendor != old.vendor:
            row.update(remote_control=vendor == "claude", mods=False, mail="hook", autocompact=None, stream=False)
        try:
            chair = roomconfig.parse_chair(name, row)
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        chairs = {**cfg.chairs, name: chair}
        if vendor == old.vendor and dataclasses.replace(cfg, chairs=chairs).model_of(name) == cfg.model_of(name):
            raise SeatError(409, f"{name} already runs {cfg.model_of(name)} on {old.vendor}")
        _check(cfg, chairs, name)
        _decorrelated(cfg, chairs, by)
        return chair

    def publish_target(self, name, chair, check=True, by=None):
        """oc#264: the promotion's registry step, called by Occupancy under the chair's lock: persist, then publish. `apply`
        takes the chair's lock before the registry's, so this can only wait on another seat's change; it waits 30 s and
        then fails closed (503), and the caller then FAILS the candidate and stops it (nothing retries).
        `check=False` is the rollback of a row that already passed once. `by` (P37-19) is the candidate's frozen target provenance:
        only "jake" skips the REV/OC same-vendor check, re-run here against the registry as it stands now; None is checked."""
        if not self._lock.acquire(timeout=30):
            raise SeatError(503, f"{name}: the seat registry is busy; the promotion failed and its candidate is stopped")
        try:
            cfg = roomconfig.current()
            self._seat(name, cfg)
            chairs = {**cfg.chairs, name: chair}
            if check:
                _check(cfg, chairs, name)
                _decorrelated(cfg, chairs, by or "unmarked")
            try:
                _save(self.path, chairs)
            except OSError as e:
                raise SeatError(500, f"the seat registry was not written ({e}); nothing changed") from e
            roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs))
            self.errors("role_limits", "; ".join(roomconfig.current().limit_errors()) or None)
        finally:
            self._lock.release()

    def _vacate_for_vendor(self, name, generation):
        """oc#246: the OC's vendor changes only while it is vacant. A dead occupant is proved dead and released first, on its
        OLD adapter at the observed `generation`, then its kept panes, and any refusal leaves the seat as it was. Then the
        seating row is marked fresh-required, durably, so the old vendor's session is history and never resumed on the new
        vendor (occupancy.spawn refuses it) until a successful fresh spawn replaces the row. A seat never ignited has no
        row and needs no mark. Runs under the seat's lock, so no spawn interleaves."""
        occ = self.occupancy
        if occ is None:
            raise SeatError(409, "the OC vendor cannot change: this daemon has no occupancy")
        self._vacate(name, "changed", "A dead occupant is released when the request carries its observed generation; retry",
                     generation)
        if occ.seating.last(name):
            try:
                occ.seating.update(name, fresh_required=True)
            except OSError as e:
                raise SeatError(500, f"{name} was not changed: its seating record was not written ({e})") from e

    def _vacate(self, name, done, hint, generation=None):
        """The vacate sequence a remove and a vendor swap share: revoke a credential nobody holds, refuse a seat that is not
        vacant (a dead occupant is first proved dead and released at the observed `generation`, when one is given), then
        stop its kept panes. A refusal names `name` and says what `hint` suggests; nothing is left half done."""
        occ = self.occupancy
        occ.revoke_stale(name)
        why = occ.vacancy(name)
        if why and type(generation) is int:
            with _as_seat_error(f"{name} was not {done}: "):
                occ.recover_dead(name, generation)
            why = occ.vacancy(name)
        if why:
            raise SeatError(409, f"{name} is not vacant: {'; '.join(why)}. {hint}")
        kept = occ.release(name)
        if kept:
            raise SeatError(409, f"{name} was not {done}: {kept}; {'the seat stays, ' if done == 'removed' else ''}retry the "
                                 f"{'remove' if done == 'removed' else 'change'}")

    def _vendor(self, name, req, cfg, by=None):
        old = self._seat(name, cfg)
        vendor = req.get("vendor")
        if vendor == old.vendor:
            raise SeatError(409, f"{name} already uses {vendor}; use the cockpit's Start fresh, or the models operation "
                                 "to change its model")
        models = req.get("models", {})
        if not isinstance(models, dict) or set(models) - {vendor}:
            raise SeatError(400, "models must name only the selected vendor")
        # Remote Control is the owner's: only their vendor change seeds it from the role default; another principal's keeps the old flag
        # (False after a Codex hop), and a non-Claude seat has none.
        rc = vendor == "claude" and (role_table.has_behavior(old.roles, "remote_control_default") if by == JAKE else old.remote_control)
        row = dict(roomconfig.chair_row(old), vendor=vendor, models=models, mods=False, mail="hook", autocompact=None,
                   stream=False, remote_control=rc)
        row.pop("exe", None)           # a Codex candidate binary id belongs to a Codex seat; leaving Codex drops it
        try:
            chair = roomconfig.parse_chair(name, row)
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        return {**cfg.chairs, name: chair}, chair, old.roles

    def _models(self, name, req, cfg):
        """The seat's whole model map, REPLACED (never merged) and checked as add checks it (cxc2 room:36218). An occupied
        seat is allowed: nothing is torn down, and its running process keeps its model until its next spawn."""
        if not isinstance(req.get("models"), dict):
            raise SeatError(400, f"{name}: models needs models, a {{vendor: model id}} table ({{}} for the defaults)")
        old = self._seat(name, cfg)
        try:
            chair = roomconfig.parse_chair(name, dict(roomconfig.chair_row(old), models=req["models"]))
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        return {**cfg.chairs, name: chair}, chair, set(old.roles)

    def _remote_control(self, name, req, cfg):
        """oc#59: the seat's Remote Control flag, for its NEXT launch (spawn.py writes it into the chair's settings at
        spawn). The whole Chair is rebuilt by parse_chair, which refuses a non-bool and a Codex seat. An occupied seat is
        allowed and nothing restarts. The owner's alone: _authorize refuses every chair."""
        if "remote_control" not in req:
            raise SeatError(400, f"{name}: remote_control needs remote_control, true or false")
        old = self._seat(name, cfg)
        try:
            chair = roomconfig.parse_chair(name, dict(roomconfig.chair_row(old), remote_control=req["remote_control"]))
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        return {**cfg.chairs, name: chair}, chair, set(old.roles)

    def _mods(self, name, req, cfg):
        """The mods pilot: the seat's room-receipts mod flag, for its NEXT launch (spawn.py adds --plugin-dir). The whole
        Chair is rebuilt by parse_chair, which refuses a non-bool and a Codex seat. An OC may set it on another seat; an
        occupied seat is allowed and nothing restarts."""
        if "mods" not in req:
            raise SeatError(400, f"{name}: mods needs mods, true or false")
        old = self._seat(name, cfg)
        try:
            chair = roomconfig.parse_chair(name, dict(roomconfig.chair_row(old), mods=req["mods"]))
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        return {**cfg.chairs, name: chair}, chair, set(old.roles)

    def _mail(self, name, req, cfg):
        """The seat's mail mode, hook or native, for its NEXT launch. parse_chair refuses any other value, a Codex seat, and
        native without mods on. A running occupant keeps the mode it launched with (native.active_mail): setting it moves
        no transport and edits no settings."""
        if "mail" not in req:
            raise SeatError(400, f"{name}: mail needs mail, one of {list(roomconfig.MAILS)}")
        old = self._seat(name, cfg)
        try:
            chair = roomconfig.parse_chair(name, dict(roomconfig.chair_row(old), mail=req["mail"]))
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        return {**cfg.chairs, name: chair}, chair, set(old.roles)

    def _stream(self, name, req, cfg):
        """Wake C: the seat's stream flag. The adapter class is chosen when the adapter is built (a daemon start or a seat
        added), so this changes the registry row and the room restart makes it live. parse_chair refuses a non-bool, a
        Codex seat and native mail."""
        if "stream" not in req:
            raise SeatError(400, f"{name}: stream needs stream, true or false")
        old = self._seat(name, cfg)
        try:
            chair = roomconfig.parse_chair(name, dict(roomconfig.chair_row(old), stream=req["stream"]))
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        return {**cfg.chairs, name: chair}, chair, set(old.roles)

    def _team(self, name, req, cfg):
        """P51: put a seat on a team, or off it (`team` null). The grammar is parse_chair's; the team's existence, arc, the seat's
        roles and the one-LEAD rule are check_teams's, which apply runs over the chair set this leaves."""
        if "team" not in req:
            raise SeatError(400, f"{name}: team needs team, a team id or null")
        old = self._seat(name, cfg)
        try:
            chair = roomconfig.parse_chair(name, dict(roomconfig.chair_row(old), team=req["team"]))
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        return {**cfg.chairs, name: chair}, chair, set(old.roles)

    def _team_rows(self):
        """The team record as it stands, {id: row}; a record that will not read refuses the change (500), never reads as no teams."""
        try:
            return teams.load(teams.path(self.path))
        except teams.TeamError as e:
            raise SeatError(500, str(e)) from e

    def team_record(self, by, op, req):
        """P51: the team record's one writer (create, update, remove, show), under the registry lock so it and the chair rows cannot
        disagree. The owner, or an OC chair on the team's own arc; never another arc's. A team is created on that arc and its arc never
        changes. Remove refuses while any seat carries the team. -> the echo: the STORED row, re-read after the write (§0.4)."""
        if op not in TEAM_OPS:
            raise SeatError(400, f"team op must be one of {list(TEAM_OPS)}, got {op!r}")
        if not isinstance(req, dict):
            raise SeatError(400, f"team {op} takes an object {{{', '.join(TEAM_OPS[op])}}}")
        extra = sorted(set(req) - set(TEAM_OPS[op]))
        if extra:
            raise SeatError(400, f"team {op} does not take {extra}; it takes {list(TEAM_OPS[op])}" +
                                 (" (a team's arc never changes)" if op == "update" and "arc" in extra else ""))
        listing = op == "show" and "team" not in req
        try:
            team = None if listing else teams.check_id(req.get("team"))
        except teams.TeamError as e:
            raise SeatError(400, str(e)) from e
        with self._lock:
            cfg, rows = roomconfig.current(), self._team_rows()
            if team is not None and op != "create" and team not in rows:
                raise SeatError(404, f"no team {team!r}")
            if op == "create" and team in rows:
                raise SeatError(409, f"team {team!r} already exists")
            arc = self._team_arc(by, cfg, req.get("arc") if op == "create" else rows[team]["arc"] if team else None)
            if listing:
                return {"op": op, "by": by, "teams": {t: {**r, "members": list(cfg.team_holders(t, "*"))}
                                                      for t, r in rows.items() if by == JAKE or r["arc"] == arc}}
            members = list(cfg.team_holders(team, "*"))
            if op == "show":
                return {"op": op, "team": team, "by": by, "row": rows[team], "members": members}
            try:
                if op == "create":
                    if arcid.project(arc) is None:
                        raise SeatError(400, f"{arc} has no Project record; create the project before its team")
                    new = teams.check_fields({"orch_ref": None, **{k: v for k, v in req.items() if k in teams.EDITABLE}, "arc": arc},
                                             f"team {team}", whole=True)
                    changed = {**rows, team: new}
                elif op == "update":
                    fields = {k: v for k, v in req.items() if k != "team"}
                    if not fields:
                        raise SeatError(400, f"team update needs one of {list(teams.EDITABLE)}")
                    changed = {**rows, team: {**rows[team], **teams.check_fields(fields, f"team {team}", whole=False)}}
                else:
                    if members:
                        raise SeatError(409, f"team {team!r} still has seats, {members}: take each off it first")
                    changed = {k: v for k, v in rows.items() if k != team}
            except teams.TeamError as e:
                raise SeatError(400, str(e)) from e
            try:
                teams.save(teams.path(self.path), changed)
            except OSError as e:
                raise SeatError(500, f"the team record was not written ({e}); nothing changed") from e
            stored = self._team_rows().get(team)
            echo = {"op": op, "team": team, "by": by, "row": stored, "members": members}
            try:
                echo["event"] = self.record(["room"], f"team {team} {op}d by {by}",
                                            {"event": f"team_{op}", "team": team, "by": by, "row": stored})["id"]
            except Exception as e:                  # noqa: BLE001 — the change is persisted; only its log row failed
                echo["audit_error"] = f"the change is made, but its log row failed: {type(e).__name__}: {e}"
                self.errors("seats", f"team {team} {op}: {echo['audit_error']}")
            return echo

    def _team_arc(self, by, cfg, arc):
        """The arc a team op acts on: the owner's any (default the room's own); an OC chair's only its own, and a different one refuses."""
        if by == JAKE:
            return arc or config.ROOM_ARC
        if by == STEWARD or not role_table.has_behavior(cfg.roles_of(by), "manages_seats"):
            raise SeatError(403, f"{by} holds no OC: the team record is kept from the cockpit or by an OC chair's room tool")
        mine = cfg.arc_of(by)
        if arc is not None and arc != mine:
            raise SeatError(403, f"{by} keeps teams on {mine} only, not {arc}")
        return mine

    def _permission(self, name, req, cfg):
        """oc#60: grant (enabled true) or revoke (false) ONE named permission on the seat. The name must be one of
        roomconfig.PERMISSIONS; parse_chair re-checks the whole row. Published at once, so the rules judge the seat's next
        tool call with it; an approved call already running is not cancelled."""
        perm, enabled = req.get("permission"), req.get("enabled")
        if not isinstance(perm, str) or perm not in roomconfig.PERMISSIONS:
            raise SeatError(400, f"{name}: permission must be one of {list(roomconfig.PERMISSIONS)}, got {perm!r}")
        if not isinstance(enabled, bool):
            raise SeatError(400, f"{name}: enabled must be true or false, got {enabled!r}")
        if name == steward.PRIMARY and steward.is_steward_room():
            raise SeatError(400, f"{name}: the Steward holds every permission inherently; they are not granted or revoked, "
                                 f"so nothing changed")
        old = self._seat(name, cfg)
        held = [p for p in old.permissions if p != perm] + ([perm] if enabled else [])
        try:
            chair = roomconfig.parse_chair(name, dict(roomconfig.chair_row(old), permissions=held))
        except RoomConfigError as e:
            raise SeatError(400, str(e)) from e
        return {**cfg.chairs, name: chair}, chair, set(old.roles)

    @staticmethod
    def _seat(name, cfg):
        chair = cfg.chairs.get(name)
        if chair is None:
            raise SeatError(404, f"{name} is not a seat; the seats are {sorted(cfg.chairs)}")
        return chair

    # ---- what an added seat needs before it is published, and gives back when it goes ---------------------------------
    def _build(self, name, chair):
        """-> the seat's folder under the chairs root if this add made it, else None, so a failed add takes it back."""
        home = config.CHAIRS_ROOT / name
        made = home if chair.workspace is None and not home.exists() else None
        try:
            if chair.workspace is None:
                (home / "work").mkdir(parents=True, exist_ok=True)
            self.adapters[name] = self.make_adapter(name, chair)
        except Exception as e:                  # noqa: BLE001 — refused by name, and nothing is published
            left = self._unbuild(name, chair, made)
            raise SeatError(500, f"{name} could not be built ({type(e).__name__}: {e}); nothing changed{left}") from e
        return made

    def _unbuild(self, name, chair, made=None):
        """-> "", or the clause naming the folder `made` that could not be taken back (it is only ever emptied)."""
        self.adapters.pop(name, None)
        self.drop_adapter(name, chair)
        if made is None:
            return ""
        try:
            (made / "work").rmdir()
            made.rmdir()
        except OSError as e:
            return f", except its folder {made}, which was left behind ({e})"
        return ""
