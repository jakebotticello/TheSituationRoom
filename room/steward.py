"""The steward room's identity (P23-2, The_Steward.md §2.1): the one place that says which room is the Steward's.

The Steward is an ordinary room daemon under the canonical registry id `steward`, made by the New Room form like any other.
What differs is decided here and nowhere else: its first seats (a Codex OC, a Claude one in LIMITED review, and a Claude REV that stays unoccupied until the
second-read flow starts it), and the predicate Steward-only paths are to key on. Today its one caller is load_config's seed.
The Steward-only tools (P23-3/P23-4) and the Desk-less exemption of the required-role policy (P23-5) are not built yet; they
gate on this daemon's own identity plus the caller holding OC through the room's roles, never on a chair name or a room id a
caller names, which is why the predicate takes no argument. Until P23-5, a Desk-requiring path refuses the Steward like any
Desk-less room.
"""
import dataclasses

from . import config, models, roomconfig

ROOM_ID = "steward"
PRIMARY = roomconfig.STEWARD_ID     # the Codex chair holding OC: `stew`, the one name seatreg's vendor switch and name check accept for it
REVIEWER = "revw"       # the Claude chair holding REV, seeded with no occupant


def is_steward_room():
    """-> True when this daemon is the Steward's."""
    return config.PROJECT == ROOM_ID


def seed_chairs(project_dir, cfg):
    """The steward room's first seats, used in place of a non-tsar room's one Claude `oc`. They seed an empty seat registry
    only (seatreg.boot); after that the registry wins. `cfg` is the config being built for this boot, which load_config has not
    frozen yet: LIMITED review (models.review_mode, P49-8: no default Codex build is pinned, or the machine selected one vendor) seeds a
    primary and a reviewer on the machine's one selected vendor (Claude when none) on another underlying model than the primary's model
    as THAT cfg resolves it (its role models, not roomconfig.current()), so the boot's pair check holds. Full mode seeds the Codex
    primary and the Claude reviewer."""
    ws = str(project_dir)
    if models.review_mode() != "limited":
        return {PRIMARY: roomconfig.Chair(vendor="codex", workspace=ws, roles=("STEW",)),
                REVIEWER: roomconfig.Chair(vendor="claude", workspace=ws, roles=("REV",))}
    vendor = models.selected_vendor() or "claude"       # a machine that selected one vendor seats both Steward chairs on it (Codex alone: no Claude seat at all)
    primary = roomconfig.Chair(vendor=vendor, workspace=ws, roles=("STEW",), remote_control=vendor == "claude")
    model = models.reviewer_model(vendor, dataclasses.replace(cfg, chairs={PRIMARY: primary}).model_of(PRIMARY))
    return {PRIMARY: primary, REVIEWER: roomconfig.Chair(vendor=vendor, workspace=ws, roles=("REV",), models={vendor: model})}
