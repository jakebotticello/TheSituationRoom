"""The TSaR profile of the Code map v2 (G64 S1): the maintained parts, the relationships imports cannot show, and the four flows.

Maintainer intent, not extraction: a part claims files by glob (first match wins, so order is the precedence), an edge says how
work travels between parts, and a flow is an ordered walk over those edges. The assembler checks all of it against the repo:
a part that claims no file, an edge whose `where` file is missing, or a flow step with no matching edge is an issue on the
graph, never a silent drop. Only the server-owned TSAR profile uses this module; any other project gets plain structure.

    PARTS: (id, label, summary, globs)            EDGES: (source part, target part, kind, label, where)
    FLOWS: (id, label, summary, steps)            steps: (source, target, kind, note)
"""

PARTS = (
    ("browser-shell", "Cockpit shell", "The page itself: its layout and its one connection to the daemon.",
     ("web/index.html", "web/room.js", "web/layout.js", "web/panel.js", "web/links.js", "web/time.js", "web/room.css", "web/fixtures*.js")),
    ("browser-panels", "Cockpit panels", "The panels the owner works in: conversation, terminal, desk, board, roster, project map.",
     ("web/panels/*", "web/terminal/*", "web/*.html")),
    ("switchboard-ui", "Switchboard pages", "The machine-wide console, Steward page and settings.", ("web/switchboard/*",)),
    ("http-server", "HTTP server", "The cockpit's API and live stream, and the door every chair's hook and tools come through.",
     ("room/server.py", "room/local_http.py", "room/stream*.py", "room/terminal.py")),
    ("router", "Router and log", "Chair tools, the one event log every message lands in, and relay mail.",
     ("room/mcp.py", "room/db.py", "room/store.py", "room/relay.py", "room/bridge.py", "room/projections.py", "room/receipts.py", "room/names.py")),
    ("judge", "Approval judge", "Decides every tool call a chair makes: allowed by rule, denied, or asked of a person.",
     ("room/approve*.py", "room/rules.py", "room/rules.toml", "room/hook_*.py", "room/approval_overrule.py", "room/resolve.py", "room/files.py")),
    ("lifecycle", "Seats and lifecycle", "Starting, booting and handing off chairs, and the seat registry.",
     ("room/occupancy.py", "room/seating.py", "room/seatreg.py", "room/seats.py", "room/requests.py", "room/lifecycle.py", "room/drift.py",
      "room/roles*", "room/roster.py", "room/spawn*.py", "room/eviction.py", "room/handoff_*.py")),
    ("canon", "Canon service", "The librarian that serves canon and the universal layer to every chair.",
     ("room/canon*.py", "room/librarian.py", "room/universal*.py")),
    ("desk-state", "Desk, board and ledger", "What waits on the owner, the project board, the phase ledger and the quiet-room alarm.",
     ("room/desk.py", "room/board.py", "room/gates.py", "room/pager.py", "room/silence.py", "room/ledger*.py", "room/phases.py", "room/directives.py", "room/lists.py")),
    ("claude-chairs", "Claude chairs", "A Claude Code session in its pane: its shim and the reading of its transcript.",
     ("room/adapter.py", "room/shim.py", "room/feed.py", "room/transcript.py", "room/activity.py", "room/claude_knock.py")),
    ("codex-chairs", "Codex chairs", "A Codex session through its app-server and the reading of its rollout.", ("room/codex.py", "room/rollout.py")),
    ("steward", "Steward", "The machine-wide assistant that works across every active room.", ("room/steward*", "room/switchboard_steward.py")),
    ("switchboard", "Switchboard and push", "The machine console, Telegram routing and the push broker.",
     ("room/switchboard*", "room/telegram*.py", "room/push_*.py", "pushbroker/*")),
    ("landing", "Git, install and landing", "Worktrees, the project map's git views, install and restart.",
     ("room/worktrees.py", "room/projectmap.py", "room/codemap*.py", "room/snapshot.py", "room/install.py", "room/skillcopy.py", "room/restart_*", "room/room_*.py")),
    ("host-window", "Cockpit window", "The native window that hosts the cockpit.", ("frame/*",)),
    ("tests", "Tests", "The room's and the cockpit's own tests.", ("room/tests/*", "web/tests/*")),
    ("canon-docs", "Canon documents", "Project rules, build specs, handoffs and changelogs.", ("canon/*",)),
)

EDGES = (
    ("browser-shell", "http-server", "http", "API calls and live stream", "web/room.js"),
    ("browser-panels", "http-server", "http", "panel reads and writes", "web/panels/desk.js"),
    ("switchboard-ui", "http-server", "http", "console reads and writes", "web/switchboard/index.html"),
    ("http-server", "router", "event", "The owner's say and ask answers", "room/server.py"),
    ("claude-chairs", "router", "event", "say, ask, answer, handoff", "room/adapter.py"),
    ("codex-chairs", "router", "event", "say, ask, answer, handoff", "room/codex.py"),
    ("router", "desk-state", "event", "asks and board rows", "room/mcp.py"),
    ("desk-state", "browser-panels", "event", "Desk and board to the cockpit", "room/desk.py"),
    ("router", "lifecycle", "event", "handoff starts a successor", "room/mcp.py"),
    ("claude-chairs", "judge", "approval", "PreToolUse hook", "room/hook_pretooluse.py"),
    ("codex-chairs", "judge", "approval", "approval callback", "room/codex.py"),
    ("judge", "router", "approval", "ask @OC, @VAL or the owner", "room/approve.py"),
    ("router", "judge", "approval", "the answer decides", "room/approve.py"),
    ("lifecycle", "claude-chairs", "process", "spawn, deliver, stop", "room/spawn.py"),
    ("lifecycle", "codex-chairs", "process", "spawn, deliver, stop", "room/codex.py"),
    ("claude-chairs", "http-server", "sse", "pane output to the cockpit", "room/feed.py"),
    ("http-server", "browser-panels", "sse", "screen and conversation", "room/server.py"),
    ("canon", "claude-chairs", "process", "canon served at boot", "room/canon_serve.py"),
    ("steward", "http-server", "http", "Steward reads and writes", "room/steward.py"),
    ("switchboard", "steward", "process", "console starts and reads the Steward", "room/switchboard_steward.py"),
)

FLOWS = (
    ("message", "Message", "An ask from a chair reaches the owner's Desk.",
     (("claude-chairs", "router", "event", "A chair asks through its room tool."),
      ("router", "desk-state", "event", "The ask becomes an open Desk row."),
      ("desk-state", "browser-panels", "event", "The Desk panel shows it to the owner."))),
    ("approval", "Approval", "A chair's tool call is judged and can ask the room.",
     (("claude-chairs", "judge", "approval", "The PreToolUse hook sends the call to the judge."),
      ("judge", "router", "approval", "A call the rules cannot settle becomes an ask."),
      ("router", "judge", "approval", "The answer comes back and decides the call."))),
    ("handoff", "Handoff", "A chair hands off and a fresh chair is started.",
     (("claude-chairs", "router", "event", "The old chair files its handoff."),
      ("router", "lifecycle", "event", "The room promotes a successor."),
      ("lifecycle", "claude-chairs", "process", "The successor is spawned and booted."))),
    ("screen", "Screen", "A chair's output reaches the cockpit.",
     (("lifecycle", "claude-chairs", "process", "The chair's pane is running."),
      ("claude-chairs", "http-server", "sse", "Its output is read and served."),
      ("http-server", "browser-panels", "sse", "The Screen panel renders it."))),
)
