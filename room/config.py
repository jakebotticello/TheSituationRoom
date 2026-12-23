"""Paths, intervals and constants. Everything here is a value; env vars override for tests."""
import os
import pathlib
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from . import flags as flag_file
from . import machine_config, registry
from . import tzcheck

REPO = pathlib.Path(__file__).resolve().parent.parent
# The room's id and its project workspace (where chairs work, canon and phases.json live). REPO stays the daemon's code
# root; for room `tsar` the two are the same folder.
PROJECT = os.environ.get("ROOM_ID", "tsar")
PROJECT_DIR = pathlib.Path(os.environ.get("ROOM_PROJECT_DIR", str(REPO)))
# oc#302 S2c-1: where TSaR's source tree (its _scratch, tools and next install's room/) lives. An installed tsar runs code
# from REPO (app\<sha>) while its source stays the checkout; every other room keeps REPO.
SOURCE_ROOT = PROJECT_DIR if PROJECT == "tsar" else REPO

# P49-13: the relay tree, the relay seats' boards folder and the old review hook's ledger folder are optional legacy inputs. Each is None
# unless its env var names it, so a bare profile has no pretend folder; every reader refuses or skips by name on None.
def _optional_dir(var):
    value = os.environ.get(var)
    return pathlib.Path(value) if value else None


RELAY_ROOT = _optional_dir("ROOM_RELAY_ROOT")
BOARDS_DIR = _optional_dir("ROOM_BOARDS_DIR")


def _decls_default():
    """The relay declarations the room reads, chosen ONCE at import (orch#53 S5; P49-13): the machine folder's canon_decls.json, no other
    default. Every reader holds this one value, and /api/identity reports it, so a room cannot read a path other than the one it reports."""
    return str(registry.machine_path().parent / "canon_decls.json")


DECLS_PATH = pathlib.Path(os.environ.get("ROOM_DECLS") or _decls_default())
# The Fable review hook's ledger (_queue.jsonl, _state.json): READ ONLY, for the cockpit's Reviews card (room/reviews.py).
REVIEWS_DIR = _optional_dir("ROOM_REVIEWS_DIR")
PROJECTS_DIR = pathlib.Path(os.environ.get("ROOM_PROJECTS_DIR", str(pathlib.Path.home() / ".claude" / "projects")))

WEB_DIR = REPO / "web"
PHASES = pathlib.Path(os.environ.get("ROOM_PHASES", str(PROJECT_DIR / "canon" / "phases.json")))
SCRATCH = PROJECT_DIR / "_scratch"

# The room's secrets live OUTSIDE the repo (oc `_366`): the browser token, the chair tokens, room.db, the seating
# record and every chair's runtime. A seat whose tree is the repo root then holds no secret root, and the fence
# (resolve.py) stays the one that was reviewed. Never in _scratch\: _scratch is working files by the repo standard, so
# the first seat that tidies it would delete the owner's approval history. The home is the ROOM_HOME env (every daemon and
# test subprocess sets it) or else the registry row's room_home; it is never derived from a path.
ROOM_HOME = pathlib.Path(registry.bound_home(PROJECT))


def dev_room():
    """P49-37: True for the dev room, the one named tsar that Create Room did not stamp. A room created as "tsar" has create.json at
    its home and takes the guest branches in runtime.py; the id alone cannot tell them apart. An unstamped adopted room named tsar
    still reads as the dev room. A function, not a constant: tests set PROJECT and ROOM_HOME after import."""
    return PROJECT == "tsar" and not (ROOM_HOME / "create.json").exists()

STATE = pathlib.Path(os.environ.get("ROOM_STATE", str(ROOM_HOME / "state")))
# The browser's token sits beside the chair tokens: the same class of secret gets one home.
TOKEN_PATH = STATE / "room.token"
ROOM_DB = pathlib.Path(os.environ.get("ROOM_DB", str(STATE / "room.db")))
CHAIR_TOKENS = pathlib.Path(os.environ.get("ROOM_CHAIR_TOKENS", str(STATE / "chair_tokens.json")))
RULES = pathlib.Path(os.environ.get("ROOM_RULES", str(REPO / "room" / "rules.toml")))
# The approval hold (p3 §4.2). The chair's settings register the PreToolUse hook at 300 s, and a hook
# that hits that cap FAILS OPEN. So the daemon's hold ends by HOLD_MAX_S, the hook gives up on its
# own at HOOK_DEADLINE_S and prints an explicit deny, and both sit strictly inside the 300.
HOLD_DEFAULT_S = 120
HOLD_MAX_S = 240
HOOK_DEADLINE_S = 270
# The room's own chairs (Phase 2: one). Their spawn record lives in SEATING; their panes' files in
# CHAIRS_ROOT\<chair>\, with the workspace at work\ (oc D2).
# The bridge switch and the silence threshold: room.toml (roomconfig.py), read at boot. WHICH chairs exist, their vendor,
# tree and roles: the seat registry (SEATS), which room.toml's [chairs] seeds once.
ROOM_CONFIG = pathlib.Path(os.environ.get("ROOM_CONFIG", str(REPO / "room" / "room.toml")))
SEATING = pathlib.Path(os.environ.get("ROOM_SEATING", str(STATE / "seating.json")))
# oc#104 slice 2 (codex.Ledger): each Codex app-server not yet seen to exit, by (pid, created), for the next boot.
CODEX_LEDGER = STATE / "codex_appservers.json"
# The seat registry (oc#50, room/seatreg.py): WHO the chairs are, after room.toml seeds it once. In STATE, so no chair can
# edit it but through the registry's own gate.
SEATS = pathlib.Path(os.environ.get("ROOM_SEATS", str(STATE / "seats.json")))
# Each role's lifecycle limits, seeded from roles.toml and edited live by the owner.
ROLE_LIMITS = pathlib.Path(os.environ.get("ROOM_ROLE_LIMITS", str(STATE / "role_limits.json")))
CHAIRS_ROOT = pathlib.Path(os.environ.get("ROOM_CHAIRS_ROOT", str(ROOM_HOME / "chairs")))
# The owner's attachments (room/attachments.py): beside STATE, not in it, because a chair may never read under STATE and the
# point of an attachment is that the chair it is sent to reads it.
ATTACHMENTS = pathlib.Path(os.environ.get("ROOM_ATTACHMENTS", str(ROOM_HOME / "attachments")))
# The test board: python -m room.testrun (and cc2's web helper) write one JSON per test file here.
TESTS_BOARD = pathlib.Path(os.environ.get("ROOM_TESTS_BOARD", str(STATE / "tests" / PROJECT)))
# The arc a room-native event belongs to, until chairs carry their own.
ROOM_ARC = os.environ.get("ROOM_ARC", "HARNESS_tsar")
ROOM_TAG = registry.tag_of({"arc": ROOM_ARC})
# The project a room chair works (its ignition names it) and the canon the room serves it at every launch, resume and
# handoff (oc#49, room/canon.py; oc g21 room:12783). Sealed here, per project: never the librarian's canon_sources.json.
# P49-2: the universal root is the machine config's `universal_root` (room/machine_config.py, read once here, strict); None when the
# file is absent (no fallback path: a launch point refuses through machine_config.require()).
_MACHINE = machine_config.load()
UNIVERSAL_ROOT = _MACHINE.get("universal_root")
# P49-3: the person's own universal doc names, in boot order, read once like the root. () when absent: there are no default names, and
# canon.universal_docs() refuses an empty list by name.
UNIVERSAL_DOCS = tuple(_MACHINE.get("universal_docs", ()))
# P49-9: the person's Codex side-install folder and the default Codex build's pin ({exe, exe_sha256, schema_sha256}), read once like the root. None and {}
# when absent: there is no default build, and room/codex.py refuses to launch one by name until a registered candidate or a pin names it.
CODEX_HOME = _MACHINE.get("codex_home")
CODEX_PIN = _MACHINE.get("codex_pin", {})
VENDORS = _MACHINE.get(machine_config.VENDORS_KEY)      # the vendor(s) the person selected (claude, codex, both), read once; None when absent: today's behaviour (models.selected_vendor)
# P49-21: the one folder every chair may reach, read once like the root. None when absent: resolve.Roots then takes this room's own tree.
PROJECTS_ROOT_CFG = _MACHINE.get("projects_root")
CANON_SOURCES = {
    PROJECT: {"universal": UNIVERSAL_ROOT,
              "foundation": str(PROJECT_DIR / "canon" / "foundation") if PROJECT == "tsar" else os.environ.get("ROOM_CANON_FOUNDATION") or None},
}
# How many of the owner's Conversation-pane messages an OC-role occupant reads at boot (room/conversation.py): the ONE
# number, read by conversation.last_from's default (owner room:14095: "make it 20").
OC_CONVERSATION_MESSAGES = 20
# oc#96 (room/ledger.py): an OC's boot slice reads the newest CONTEXT_NOTES notes and CONTEXT_JAKE of the owner's words since
# the last canon promotion, the words also capped at CONTEXT_BYTES (cxc2 room:41253); any other chair's, its own notes.
CONTEXT_NOTES = 20
CONTEXT_JAKE = 20
CONTEXT_BYTES = 16 * 1024
# P22-3/4 (room/directives.py): the OC boot's Standing Orders and open Current Goals are carried whole, so the bound is on the
# whole of them together; a write that would pass it is refused by name.
DIRECTIVE_BYTES = 8 * 1024
# The rendered handoff document is a short action doc, never over HANDOFF_BYTES (note 73581, cxc2 73676): `next` is
# refused over NEXT_BYTES, and this generation's notes and the chair's board rows are cut to their own quotas.
HANDOFF_BYTES = 20 * 1024
NEXT_BYTES = 1536                # oc#187: a handoff's next; a doc= handoff is refused over DOC_BYTES
DOC_BYTES = 8 * 1024
ROW_CHARS_OC, ROW_CHARS, CHANGE_CHARS = 300, 400, 240   # oc#188: one concise line per note row (ruling + why) and per change row
NOTES_BYTES = 6 * 1024
ROWS_BYTES = 8 * 1024
NOTE_LINE_CHARS = 200
# P13-6, the handoff drift review (room/drift.py; oc room:119420, cxs2 room:119417): an OC's rendered handoff is checked
# before it files by ONE reviewer from the other vendor, keyed here by the REVIEWER's vendor. Advisory: at the ceiling,
# or on any failure, it files marked unverified. One cited source is cut to DRIFT_SOURCE_BYTES and all of them together
# to DRIFT_PROMPT_BYTES. The document's review section takes DRIFT_BYTES out of the rows quota, so HANDOFF_BYTES holds.
DRIFT_MODELS = {"codex": "gpt-6.1-sol", "claude": "claude-sonnet-5-5"}
DRIFT_CEILING_S = 180
DRIFT_LATE_S = 600                  # P13-16 (oc#199): the reviewer runs on to here; the filing still happens at DRIFT_CEILING_S, and a verdict after it is said to the chair as a late review
DRIFT_BYTES = 3 * 1024
DRIFT_SOURCE_BYTES = 8 * 1024
DRIFT_PROMPT_BYTES = 96 * 1024
# oc#188 (room/reviewer.py): the room runs each Fable review QCA approves itself. The models are tried in order, the next
# only after a quota or credit wall; the ceiling covers them together. Reviews are written to FABLE_REVIEWS_DIR.
FABLE_MODELS = ("fable", "opus")
FABLE_CEILING_S = 660
FABLE_REVIEWS_DIR = ROOM_HOME / "reviews"
# oc#96 slice 2 (room/prompts.py): how long after the room types a line its transcript input still counts as the room's.
# A guess until the first live run measures it: a wake enqueues within a second, even into a busy pane.
PROMPT_WINDOW_S = 120
CANON_READ_CAP = 1024 * 1024       # a bound on the room's own read of one source to hash it (no packet caps: the chair reads)
# The ONE room-owned folder the manifests are written to (oc room:13100): never a chair's work\, never a room secret
# (state\, chairs\), so a chair's Read of it is not refused, and rules.py grants a booting occupant its own manifest.
# Its path names `tsar-room`, a SECRET word for shell since 34a: rules.py lifts only the booting chair's own exact
# manifest and READ paths from that word check (oc#49 option a), so a chair that reads by shell can still boot.
CANON_MANIFESTS = pathlib.Path(os.environ.get("ROOM_CANON_MANIFESTS", str(ROOM_HOME / "canon")))
# P21-5 (switchboard contract §5): the universal docs boot and anchor read come from this room's own verified snapshot copy
# when ROOM_UNIVERSAL_SNAPSHOT=1 (per-room cutover, default off = the configured source folder; T8 removes the flag). In
# snapshot mode a missing or invalid copy refuses by name and never falls back to the source. The copy sits beside canon/,
# outside state\ and chairs\, so a booting chair's manifest READ grant covers it like the manifests.
UNIVERSAL_SNAPSHOT = os.environ.get("ROOM_UNIVERSAL_SNAPSHOT") == "1"
# P21-2 (switchboard contract §4/§6): with the fleet marker present (registry.marker_path; registry_writes_via_switchboard beside
# the machine registry) this room refuses, by name, the seven registry and lifecycle writes
# (/api/rooms/create|configure|hide|unregister|start|stop|restart), so the switchboard is their one writer. Absent = the room
# still writes. OFF IS NOT AN ISSUANCE GATE: retirement is done only when EVERY running room has this refusal installed AND the
# marker is present before the first switchboard token is issued. Present removes the cockpit Projects page's writes (and the
# room switcher's start of a stopped room) until a switchboard client works. ROOM_REGISTRY_WRITES_VIA_SWITCHBOARD=1 is a test
# override that can only force it ON.
REGISTRY_WRITES_VIA_SWITCHBOARD = os.environ.get("ROOM_REGISTRY_WRITES_VIA_SWITCHBOARD") == "1"
# T3 switchboard features, per room (orch 492651): this room's flags file (room/flags.py), inside its fenced secret folder and written only by
# the owner. Absent = letters_in and letters_out on, telegram off (a stated false closes one); a bad file refuses boot by name; ROOM_LETTERS_IN / ROOM_LETTERS_OUT / ROOM_TELEGRAM_VIA_SWITCHBOARD=1 are test overrides
# that can only force a flag ON. Read once, by the room's main() through load_flags() (never at import: the switchboard imports config and
# must not read a room's file), so a flip takes effect at the room's next restart. Until then every flag is off (tests that never load see that).
FLAGS = flag_file.Flags({name: False for name in flag_file.ROOM_KEYS}, {name: "default" for name in flag_file.ROOM_KEYS})
# letters_in (S2c1, contract §3): the room answers POST /api/letters/deliver (room/letters_in.py); off, the route is a 404 (on unless flags.json says false).
LETTERS_IN = FLAGS["letters_in"]
# telegram_via_switchboard (S3c, design r2 §4-§5): this room does not poll Telegram, migrate the pairing or read it: its `say to=phone` and the
# no-OC reply go through the switchboard's POST /api/telegram/send, and it still drains its own inbox. Off, today's path.
TELEGRAM_VIA_SWITCHBOARD = FLAGS["telegram_via_switchboard"]
# letters_out (S2c3b, contract §3): a chair's `say` to one name@<other room's tag> is handed to the switchboard (room/letters_out.py); off, a
# foreign tag is refused by name as before.
LETTERS_OUT = FLAGS["letters_out"]


def load_flags():
    """Read this room's flags file (strict: a bad file raises FlagsError) and set FLAGS and the three flag constants."""
    global FLAGS, LETTERS_IN, TELEGRAM_VIA_SWITCHBOARD, LETTERS_OUT
    FLAGS = flag_file.load(STATE / flag_file.FILE, flag_file.ROOM_KEYS, defaults=flag_file.ROOM_DEFAULTS)
    LETTERS_IN, TELEGRAM_VIA_SWITCHBOARD, LETTERS_OUT = FLAGS["letters_in"], FLAGS["telegram_via_switchboard"], FLAGS["letters_out"]


def registry_writes_moved():
    """The fleet switch is the marker file beside the machine registry (registry.writes_moved), read per request, so one Desk write
    flips every running room with no restart. The env var above is a test override that can only turn this ON, never a present
    marker OFF. One call is one snapshot: a handler that needs the answer twice keeps it."""
    return REGISTRY_WRITES_VIA_SWITCHBOARD or registry.writes_moved()
UNIVERSAL_COPY = ROOM_HOME / "universal"
# THE relay bridge switch (Phase 4 rows 1-2, cxc `_34` §4): read ONCE at boot and frozen. Off: no relay file is scanned,
# enqueued, marked read or written, in either direction; the relay assets stay where they are. room.toml's
# `[bridge] enabled` sets it at boot (`__main__.load_config`); ROOM_BRIDGE, if set, must agree or the boot refuses.
BRIDGE_ENABLED = os.environ.get("ROOM_BRIDGE", "off").strip().lower() != "off"      # P49-13: off unless room.toml or ROOM_BRIDGE says on

HOST = "127.0.0.1"
PORT = int(os.environ.get("ROOM_PORT", "8787"))

# Poll intervals in seconds. The desk is derived from the relay scan, so it shares "relay".
INTERVALS = {"relay": 1.0, "roster": 5.0, "board": 3.0, "usage": 5.0, "bridge": 2.0, "tests": 2.0, "activity": 0.5,
             "reviews": 10.0, "silence": 30.0, "phases": 5.0, "retired": 60.0, "pager": 15.0, "utilization": 300.0,
             "native": 1.0, "runner": 15.0, "watch": 60.0}      # the native mail control files (native_ctl) and the hook-return reconcile;
                                                 # runner: P21-56's poll of the elevated runner's outbox
# A guest's advisory next check, seconds, by the room's mode (oc#227 checkin). The guest arms its own timer; the room never does.
GUEST_CHECK_S = {"live": 120, "away": 300, "dormant": 1800}
# Retired panes (oc g59 room:41001): below this much free physical memory the reaper stops the oldest kept pane, one per
# pass. A soft early reap, no count cap (cxc2 room:40972). A kept pane is ~350 MB (cc6's proctree, 9-26).
RAM_FLOOR_BYTES = 4 * 2**30
# The Steward's resource watch (steward_watch.py, P36-15): alert at this TSaR working set, or below this much machine free RAM.
# 16 GB is half the box's 31.9 GB; 2 GiB is under a normal day's free RAM (5 GB on 10-30) and over the 9-24 incident (0.3 GB).
WATCH_WORKING_SET_BYTES = 16 * 2**30
WATCH_FREE_BYTES = 2 * 2**30
WATCH_MEMORY_S = 300            # how often the memory check runs; the poller looks every INTERVALS["watch"]
# P36-16 disk watch: alert at a project tree (project folder plus room home) of this size, a gain of this much inside an hour,
# or a drive under this much free. The 10-29 runaways were ~125 GB (one room) and ~120 GB (another).
WATCH_TREE_BYTES = 50 * 2**30
WATCH_GROWTH_BYTES = 10 * 2**30
WATCH_DRIVE_FREE_BYTES = 50 * 2**30
WATCH_DISK_S = 3600

# The lifecycle watch (room/lifecycle.py, owner 9-24 via oc _883): when the room tells a Claude seat to find a seam or
# to hand off. The room notifies; the seat acts.
# Role -> (seam, handoff, hard stop) in USED context tokens (room/context.py: input + cache creation + cache read),
# whatever the chair's window (oc g83 room:70837). Owner room:131468, 131892 (oc#182, note room:131904): no turn points,
# one set per role. These only SEED ROLE_LIMITS; the live numbers are the owner's, from Settings > Roles
# (roomconfig.RoomConfig.role_limits). A chair's limits are the lowest of each across its roles (limits_of).
# seam = find a seam; handoff = hand off now (urgent); hard stop = the room closes the chair's work (approve.capped).
CC_TCP_HEADROOM = 10         # window-relative: models.tcp_at_k, the hard stop's ceiling, handoff_override.SAFETY_PCT
CC_MAX_COMPACTIONS = 1       # no compactions (owner room:72791): an ENG or QC seat that compacts once is ordered to hand off
OC_MAX_COMPACTIONS = 1       # no compactions for OC: any one is told to OC and put on the Desk
# The hard stop (owner room:43352, oc#182): ENFORCED by approve.Approvals.capped for every chair, never a notice. A token
# count the room cannot read fails CLOSED once the occupant has been booted CAP_GRACE_S, so a new chair is not refused
# before its first turn is counted.
CAP_GRACE_S = 60
CAP_READ_STALE_S = 300       # approve.capped: an unreadable count falls back to the last good one for this long
OC_PRESS_S = 600             # lifecycle: an OC past its hard stop with no successor starting is told to hand off this often
CAP_STALE_S = 30             # The owner's handoff hold: a turn or context reading older than this ends it (handoff_override)

# Which model a chair runs, and that model's window, are NOT here: room/models.py is the sealed catalog and
# RoomConfig.model_of the one owner (oc#40 slice 1, oc room:11291/11339). Each chair's launch names its model.
# Claude's own auto-compact is the BACKSTOP, not the path: the lifecycle watch orders a handoff at its role's
# handoff limit, and auto-compact at 95% of the chair's OWN model's window only catches a seat that blew through that
# (oc room:4858, room:4864). Every Claude chair gets it unless room.toml names its own; roomconfig refuses any window
# at or below that model's window-relative TCP point (models.tcp_at_k, 100 - CC_TCP_HEADROOM).
CHAIR_AUTOCOMPACT_PCT = 95
# Permissions that widen a vendor's filesystem scope only on its next spawn; /api/state publishes the same tuple for UI.
LAUNCH_PERMISSIONS = ("edit_skills", "configs", "use_disk")
# The DESK or Edit Skills chair's extra skill directories in Claude's --settings. The room hook still judges each call.
DESK_DIRS = (pathlib.Path.home() / ".claude" / "skills", pathlib.Path.home() / ".codex" / "skills")

# The usage brake (oc#80: p6 §13; oc g54 room:36440, room:36643; room/brake.py). A vendor's ceiling is the used share, 0 to
# 1, of its LONG window (Claude's 7-day, Codex's weekly) at or past which a FRESH spawn of that vendor's chair is refused;
# None is off. Only a sample younger than USAGE_FRESH_S may refuse: a working room refreshes each vendor's reading every
# 15 s or less and the long window moves 2 points at most in 10 min (cc7 room:36622), so an older one allows the spawn and
# says so. MAX_CHAIRS caps how many seats the registry holds (seatreg add); None is no cap. Off by default, here, in code.
USAGE_CEILINGS = {"claude": None, "codex": None}
USAGE_FRESH_S = 600
MAX_CHAIRS = None
# The grammar of a Claude --autocompact window: "<n>k" up to 9999k, never "auto" (cxc2 room:9044, room:10084).
# roomconfig compiles it. spawn.py keeps a literal copy because it also runs as a bare script (the statusLine command),
# where a package import fails; test_autocompact pins the two together.
AUTOCOMPACT_GRAMMAR = r"[1-9][0-9]{0,3}k"

# The chair's own handoff request (room/requests.py, oc#45): the durable record, the snapshot bytes at rest (a room
# secret, like the log), the largest document the room reads, and how long a finished request's bytes are kept. A
# successor's late ack is the one not-going alarm's (occupancy.NOT_GOING_S, oc#88).
REQUESTS = STATE / "requests.json"
REQUEST_DOCS = STATE / "requests"
HANDOFF_DOC_CAP = 256 * 1024
REQUEST_KEEP_S = 7 * 24 * 3600

# Every withdrawn ask is also sent here, by the room tool and by the Desk alike (the owner, room:5009: "so nothing gets
# nuked without you being told").
WITHDRAW_TOLD = "oc"

# Relay folders read, in order. The legacy pair is read if it holds mail, never written.
RELAY_FOLDERS = ("inbox", "read", "to-cc", "to-cw")

# P49-23: the machine's working zone is the machine config's `time_zone`, UTC when absent (UTC binds timezone.utc, which needs no zone data). The
# name ET is kept for the bound zone object, which every clock reader uses; it is no longer New York. preflight.require() has already refused a
# zone this Python cannot find, so a launch never reaches a bare ZoneInfoNotFoundError here.
TIME_ZONE = _MACHINE.get(machine_config.ZONE_KEY, machine_config.DEFAULT_ZONE)
# P56-10: the New York zone resolves through tzcheck, whose vendored tzdata is the fallback on a machine with no time-zone database.
ET = (timezone.utc if TIME_ZONE == machine_config.DEFAULT_ZONE else tzcheck.eastern() if TIME_ZONE == tzcheck.ZONE
      else ZoneInfo(TIME_ZONE))
LEGACY_ET_ZONE = "America/New_York"      # its stamps keep the label every reader and chair command already knows, "ET" (never EST/EDT)


def zone_label(moment):
    """The label a stamp carries for `moment` (an aware datetime in ET): "ET" on a New York machine, else the zone's own abbreviation ("UTC", "PST")."""
    return "ET" if TIME_ZONE == LEGACY_ET_ZONE else moment.strftime("%Z")


def wh_stamp():
    """The header time read off the clock now, in the machine's zone: '2026-09-20 20:18:42 ET   [WH clock]'."""
    now = datetime.now(ET)
    return f"{now:%Y-%m-%d %H:%M:%S} {zone_label(now)}   [WH clock]"

READ_MAX_BYTES = 512 * 1024      # one relay file
BODY_MAX_BYTES = 256 * 1024      # one POST body
JAKE_BODY_CAP = 65536            # The owner's own /api/say message (oc room:5169); the chairs' MCP discipline cap is mcp.BODY_CAP
WRITE_RETRIES = 25               # exclusive-create attempts for a from_jake_ number
