"""The boot-frozen role table; stored keys and behavior vocabulary are code contracts."""
import dataclasses
import pathlib
import re
import tomllib
from types import MappingProxyType

ROLES = ("OC", "ENG", "DESK", "QCA", "REV", "VAL", "STEW", "LEAD")
OWNER_ROLES = ("OC", "STEW")      # the owner seat of an arc: OC everywhere, STEW in the Steward room; one per arc, and every owner gate takes either
PERMISSIONS = {"browser": "Browser", "edit_skills": "Edit Skills", "git_push": "Git Push",
               "configs": "Configs", "use_disk": "Use Disk", "delete": "Delete"}
RETIRED_PERMISSIONS = ("readonly_shell", "full_shell")
BEHAVIORS = frozenset({
    "receives_escalations", "validates", "stands_in_for_escalations", "commits",
    "confined_to_workspace", "builds", "routine_writes", "reads_secrets_openly",
    "no_direct_config_edit", "decides_review_queue", "owns_conversation", "warm_handoff",
    "ledger_handoff", "never_hard_stopped", "remote_control_default", "manages_seats",
    "managed_by_manager", "owner_tools", "closes_jake_asks", "writes_memory",
    "excluded_from_surplus", "held_when_away", "manages_team",
})
TARGETS = ("receives_escalations", "validates", "stands_in_for_escalations")
ROLE_SKILL = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
NAME = re.compile(r"[A-Z][A-Z_]{0,6}[A-Z]")
ALIAS = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
FIELDS = frozenset({"role", "purpose", "name", "aliases", "skill", "permissions", "limits",
                    "max_holders", "scope", "order", "behaviors"})


class RoleTableError(ValueError):
    """The room refuses a table whose authority or spelling is ambiguous."""


@dataclasses.dataclass(frozen=True)
class Table:
    rows: object
    aliases: object
    display: str
    fallback_role: str


def _only(table, keys, where):
    if not isinstance(table, dict):
        raise RoleTableError(f"roles.toml {where}: must be a table")
    unknown = sorted(set(table) - set(keys))
    if unknown:
        raise RoleTableError(f"roles.toml {where}: unknown fields {unknown}")


def _sequence(row, field, where):
    value = row.get(field)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise RoleTableError(f"roles.toml {where}.{field}: must be a list of strings")
    return value


def validate(text):
    """Pure parse/validation, also used by the Desk before it lands a table."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise RoleTableError(f"roles.toml does not parse: {e}") from e
    _only(doc, {"display", "fallback_role", "roles"}, "root")
    fallback = doc.get("fallback_role")
    if fallback not in ROLES:
        raise RoleTableError(f"roles.toml fallback_role: must be one of {ROLES}")
    display = doc.get("display")
    _only(display, {"format"}, "display")
    fmt = display.get("format")
    if not isinstance(fmt, str) or not fmt.isprintable() or "{NAME}" not in fmt:
        raise RoleTableError("roles.toml display.format: printable format requires {NAME}")
    remaining = fmt
    for field in ("{NAME}", "{n}", "{LAB}"):
        remaining = remaining.replace(field, "")
    if "{" in remaining or "}" in remaining:
        raise RoleTableError("roles.toml display.format: only {NAME}, {n}, {LAB} are allowed")
    table = doc.get("roles")
    _only(table, ROLES, "roles")
    missing = sorted(set(ROLES) - set(table))
    if missing:
        raise RoleTableError(f"roles.toml roles: missing rows {missing}")
    rows, aliases, orders = {}, {}, {}
    for key in ROLES:
        row = table[key]
        _only(row, FIELDS, key)
        missing = sorted(FIELDS - {"max_holders"} - set(row))
        if missing:
            raise RoleTableError(f"roles.toml {key}: missing fields {missing}")
        for field, lo, hi in (("role", 1, 40), ("purpose", 0, 300)):
            value = row[field]
            if not isinstance(value, str) or not lo <= len(value) <= hi or (value and not value.isprintable()):
                raise RoleTableError(f"roles.toml {key}.{field}: requires {lo} to {hi} printable characters")
        for field, grammar in (("name", NAME), ("skill", ROLE_SKILL)):
            if not isinstance(row[field], str) or not grammar.fullmatch(row[field]):
                raise RoleTableError(f"roles.toml {key}.{field}: invalid value {row[field]!r}")
        names = _sequence(row, "aliases", key)
        for name in names:
            if not ALIAS.fullmatch(name):
                raise RoleTableError(f"roles.toml {key}.aliases: invalid spelling {name!r}")
        for name in (key, row["name"], *names):
            token = name.upper()
            other = aliases.get(token)
            if other is not None and other != key:
                raise RoleTableError(f"roles.toml aliases: {name!r} belongs to both {other} and {key}")
            aliases[token] = key
        perms = [p for p in _sequence(row, "permissions", key) if p not in RETIRED_PERMISSIONS]
        unknown = sorted(set(perms) - set(PERMISSIONS))
        if unknown:
            raise RoleTableError(f"roles.toml {key}.permissions: unknown names {unknown}")
        if "delete" in perms:
            raise RoleTableError(f"roles.toml {key}.permissions: delete is never a role default; only an explicit grant turns it on")
        flags = _sequence(row, "behaviors", key)
        unknown = sorted(set(flags) - BEHAVIORS)
        if unknown or len(flags) != len(set(flags)):
            raise RoleTableError(f"roles.toml {key}.behaviors: unknown or duplicate flags {unknown or flags}")
        limits = row["limits"]
        if (not isinstance(limits, list) or len(limits) != 3 or not all(type(n) is int for n in limits)
                or not 0 < limits[0] < limits[1] < limits[2]):
            raise RoleTableError(f"roles.toml {key}.limits: requires 0 < seam < handoff < hard")
        maximum = row.get("max_holders")
        if "max_holders" in row and (type(maximum) is not int or maximum < 1):
            raise RoleTableError(f"roles.toml {key}.max_holders: requires an integer >= 1")
        if row["scope"] not in ("arc", "room"):
            raise RoleTableError(f"roles.toml {key}.scope: requires arc or room")
        order = row["order"]
        if type(order) is not int:
            raise RoleTableError(f"roles.toml {key}.order: requires an integer")
        if order in orders:
            raise RoleTableError(f"roles.toml order: {orders[order]} and {key} both use {order}")
        orders[order] = key
        rows[key] = MappingProxyType({**row, "aliases": tuple(names), "limits": tuple(limits),
                                     "permissions": tuple(dict.fromkeys(perms)), "behaviors": tuple(flags)})
    for flag in TARGETS:
        # STEW, the Steward room's owner, carries receives_escalations beside OC: the target is "@OC", which holders() resolves to
        # whichever owner role the arc has, so exactly one role OTHER than STEW names the flag, and STEW never carries the others.
        owners = [key for key, row in rows.items() if flag in row["behaviors"] and key != "STEW"]
        if "STEW" in rows and flag in rows["STEW"]["behaviors"] and flag != "receives_escalations":
            raise RoleTableError(f"roles.toml STEW.behaviors: {flag} belongs to one role other than STEW")
        if len(owners) != 1:
            raise RoleTableError(f"roles.toml {flag}: exactly one role required, found {owners}")
    return Table(MappingProxyType(rows), MappingProxyType(aliases), fmt, fallback)


def load(path):
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as e:
        raise RoleTableError(f"roles.toml unreadable at {path}: {e}") from e
    return validate(text)


_TABLE = load(pathlib.Path(__file__).with_name("roles.toml"))
ROLE_TABLE, ROLE_ALIASES = _TABLE.rows, _TABLE.aliases
DISPLAY_FORMAT, FALLBACK_ROLE = _TABLE.display, _TABLE.fallback_role
ROLE_ADDRESS = re.compile(r"@(" + "|".join(map(re.escape, ROLE_ALIASES)) + r")", re.IGNORECASE)


def role_key(role):
    return ROLE_ALIASES.get(role.upper(), role) if isinstance(role, str) else role


def is_owner(held):
    """Whether any role in `held` is an owner role (OC, or STEW in the Steward room)."""
    return bool(set(map(role_key, held)) & set(OWNER_ROLES))


def with_behavior(flag):
    if flag not in BEHAVIORS:
        raise ValueError(f"unknown role behavior {flag!r}")
    return tuple(key for key, row in ROLE_TABLE.items() if flag in row["behaviors"])


def has_behavior(held, flag):
    return bool(set(map(role_key, held)) & set(with_behavior(flag)))


def may_delete(perms):
    """Whether a chair holding the named permissions `perms` may really delete: its Delete tick is on now. The tick is the owner's own
    per-seat grant and any seat can hold it, whatever its role (G100); an unticked seat never deletes."""
    return "delete" in perms


def role_scope(role, arc):
    return "*" if ROLE_TABLE[role_key(role)]["scope"] == "room" else arc


def selector_address(address):
    """Canonical selector spelling without resolving a holder or changing seat addresses."""
    if isinstance(address, str) and address.startswith("@"):
        key = role_key(address[1:])
        if key in ROLE_TABLE:
            return "@" + key
    return address
