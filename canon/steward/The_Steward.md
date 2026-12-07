---
type: spec
description: Build spec for the Steward, the machine-wide seat that stands in for the owner across rooms
status: living. Lives in canon/steward/, the Steward's shipped foundation
generated: { by: TSaR, at: 2026-11-19 }
---
# The Steward: build spec

Charter: `canon/steward/Steward_Charter.md`. This spec says how the charter gets built. It adds no power the charter
doesn't grant.

## 1. What the owner gets (plain language)

· **One seat for the whole machine.** You talk to the Steward in its own window, the same way you talk to an OC. It
  belongs to TSaR, not to any project, and it's there whether or not any project room is open.
· **It knows every room.** Each room hands it a short current brief: what the OC says is going on, open work, who's
  seated. It can read a room's log, board and roster, and drill into its records when the brief doesn't add up. For
  each room it says what was reported, what it checked, and what it doesn't know. Secrets are never shown to it.
· **It gets your small share first.** When a room would otherwise stop and wait on you, the Steward is woken instead.
  That covers an ask to you about git, seating, cross-room conflicts or the push broker; a refused push; or a room
  missing a required seat. It fixes what its mandate covers and tells you what it did.
· **It seats a missing chair.** If a room can't move because it has no OC, Desk or VAL, the Steward seats one.
· **It untangles git through the room's own Desk.** It never commits or pushes itself.
· **"The rules said no" becomes one clear ask.** When a rule blocks work that should happen, you get one message:
  what failed, which rule stopped it, exactly what it wants done, what that touches and how to undo it. You approve
  with the overrule the room already gives you (the click, or the reply word the room recognizes) in the room where
  the call is held.
· **Two models behind it (full mode: both vendors configured and verified).** Codex runs it day to day. Claude gives a blind second read on every decision that changes
  a rule or authority, and on rulings between rooms. You see both views when they disagree.
· **Its spend is on the usage card from the first day it runs.** The allowance starts high and gets tuned down.
· **It sleeps until something happens.** It wakes on your message, the events above, or a check-in you set.

## 2. Architecture

### 2.1 Host: the product, one host process, never a project room

The Steward is part of TSaR the product, not a room the owner creates. The Switchboard runs inside the Steward host.
One product entrypoint, owned by one scheduled task, starts two components in one process:

· **(i) The agent runtime:** the existing room runtime (Store, Log, Occupancy, adapters, MCP, timers, second read)
  running the Codex `oc` and Claude `revw` seats.
· **(ii) The switchboard:** the existing switchboard HTTP router, canon, Telegram and delivery services. The
  Switchboard is a function inside the Steward host, not a peer of it.

Runtime start and stop are extracted from `room.__main__` and `switchboard.main` as callable APIs, so neither is a
nested blocking main. The first slice keeps both current listeners; merging routers, ports and auth is deferred (§4).

· **Identity:** a builtin service descriptor, not a `registry.create` row and not a Projects entry. Internally the
  room id and arc stay `steward`, so link and second-read bindings don't change. `__main__._select_room` requires a
  stored row and sets `ROOM_ID`, `HOME`, `PORT` and `PROJECT_DIR` process-wide before imports; the host binds the
  service context from the descriptor before any config-dependent import. Home, port, link and credential lookups and
  the `resolve` home fences find the Steward through the descriptor. Ordinary project validation stays strict.
· **Storage:** product-managed runtime storage for the Steward's state, its agent's working directory and scratch,
  separate from the installed assets and behind the same secret fences. No project folder, repo, canon foundation or
  `AGENTS.md`/`CLAUDE.md` scaffolding.
· **Boot assets:** the charter and this spec ship with the install, hash-pinned, and the Steward boots from them.
  `install.PAYLOAD` ships `room`, `web`, `pushbroker`, `canon/project`, `canon/steward` and `canon/anchors`, so
  packaging and boot-source selection are part of the host build (§3). Nothing boots from the checkout.
· **Seats and roles, stated explicitly:** the Codex `oc` seat holds the host's **OC role**: phone, seat and approval
  powers **over the Steward host only**. Starting and stopping its Claude reviewer is its ordinary seat power. No OC
  authority reaches a project room; every cross-room power is a §2.5 endpoint. The Claude `revw` seat holds REV and is
  normally stopped. The descriptor names the Codex OC seat, replacing the one-Claude-`oc` boot rule for non-primary
  rooms (__main__.py:139-142) for this host only, pinned.
· **Health:** product administration (the switchboard functions, install, health) serves when the agent fails to
  start or authenticate. The cockpit shows each component's health separately, never one badge for both.
· **One crash domain:** stop, activate and restart are designed for the pair and their agent sessions. A host restart
  is verified by both components coming back.
· **Migration:** the `TSaRSwitchboard` task, its health and the install Controller, and any steward room already
  created as a project room, move to the one host: one listener per service, one seat set, records and links kept,
  with explicit partial, refusal and rollback. What exists is read through governed readers before deciding what
  migrates.
· **What degrades, on purpose:** no DESK, no worktrees, no phase ledger of its own. The Steward's build is tracked on
  the product's own ledger.
· **Not a project room.** Nothing may depend on any project room being open. The host is the product, and it runs with
  every project room stopped.

**First-slice acceptance:** with every project room stopped, a fresh product install starts the switchboard functions
and the Steward conversation with no Create step and no project row; peer auth, link and second-read boundaries are
unchanged; management serves while the model is unavailable; one host restart brings both components back. No new
elevated action or auto-enrollment authority comes with it.

### 2.2 The link: daemon to daemon, never through the model

The guest path can't carry this. `codex queue --thread` is an external turn, guest wakes need guest mail, and Codex
chairs refuse connectors outside the fixed MCP set. So the Steward reaches rooms through **one host-owned link between
daemons**:

· **Issued, never enrolled:** the switchboard's fleet pass (`steward_link.Links.ensure`) issues every registered
  room's **link credential**; there is no enroll or revoke step, because the Steward is the room's Principal. The
  credential is stored in both rooms' `state\` and never placed in any tool result, prompt or log.
· **Room → Steward (wakes):** on a §2.6 event, the room's daemon POSTs the event to the steward daemon's
  `/api/steward/event` on 127.0.0.1, authenticated by the link credential. The steward daemon delivers it to its
  `oc` chair through the **existing delivery path** (bridge enqueue → Waker → occupancy.deliver), so idle,
  busy, handoff and generation binding behave exactly as they do for any OC's mail. An event for a revoked link is
  refused and logged.
· **Steward → room (reads and actions):** the `oc` chair calls new MCP tools on **its own** daemon
  (`rooms`, `room_brief`, `room_read`, `room_state`, `room_say`, `seat_missing_role`). The steward daemon makes the
  matching call to the target room's `/api/steward/*` endpoint with the link credential. The chair never holds a
  token. The target room re-checks the credential on every call and binds it to its own room id.
· **Not used:** guest enrollment, `codex queue`, any global MCP relaxation, any unfenced external turn.
· When native cross-room mail ships, it may replace `room_say`. Nothing here blocks it.

### 2.3 Room briefs

Each room serves `GET /api/steward/brief`: room id, mode, roster (seat, roles, state, generation), the current OC's
latest handoff `next=` text and its newest notes, open board rows with owners, the phase ledger's open phases, and
pending asks to the owner. The room assembles it from its own records, so OCs do no extra writing. The Steward
refreshes a brief on each wake from that room, on each OC handoff in that room, and at each check-in. It's never
cached past one check-in.

### 2.4 Reading state without secrets: field projections

The charter's boundary is the secret, not the filename. Each room serves `GET /api/steward/state` as **per-record
field projections**: only the fields named below are read, unknown fields are omitted, and a missing or malformed
record is named as such, never guessed.

· **seats:** name, roles, vendor, model, tree, mods, stream.
· **seating:** chair, generation, state, presence, workspace path, pid and start time.
· **requests and handoffs:** id, chair, phase, filed and updated times, document path and sha.
· **role limits, mode, lifecycle:** the numbers and states only.
· **Codex app-servers:** chair, pid, started.
· **failure records:** event kind, chair, time, a normalized failure code or type, and a diagnostic summary the room
  builds explicitly. Never raw exception text or a stored request payload.
· **approvals:** the existing preview (tool, summarized input, verdict), never the stored call JSON.

Never projected at all: `room.token`, `chair_tokens.json`, `guests/*.token`, `push_client.json`, the Telegram
pairing, keystore keys, any field named for a credential.

**The same export boundary covers every link payload,** not just `state`: briefs (§2.3), `room_read` results and
events (§2.6) carry structural operational fields plus the room's existing safe summaries and previews, unknown
fields are omitted, and the existing redactor (`approval_overrule.redacted()`, `SECRET_SHAPED`,
approval_overrule.py:22-30, codex.py:130) runs afterward as defense in depth. Log and note text stays readable,
because that's the point of a brief. **The regex alone doesn't guarantee that no short secret survives in free
text;** the projection is the boundary, and the redactor is the backstop.

### 2.5 The mandate's powers and the authority seam

Each power is a target-room endpoint behind the link credential, re-verified server-side on every call. Each call
writes a receipt in the target room's log and in the steward room's log, linked by one id. If either write fails,
that failure is reported in the log that did succeed. There's no claim of cross-database atomicity.

1. **Seat a missing required role.** The target room computes the missing role itself from its role table: no OC,
   DESK or VAL where one is required. The Steward names only the role. The room uses the role's default template,
   vendor, model and tree; the caller can't add roles, permissions or launch arguments. **An existing stopped seat
   that holds the role is started (recover/start), not duplicated.** An occupied seat is never stopped or removed.
2. **Git through the Desk:** no new power. The Steward `room_say`s to that room's Desk, seating one first under power
   1 if none is seated. Each repo keeps one landing owner.
3. **Rooms at cross purposes:** no new power. The Steward reads both rooms and posts its ruling and the why to both
   OCs. An OC that disagrees takes it to the owner.
4. **Broker without elevation:** reads of refusals and grant state, and cross-room restart sequencing (who must OK,
   who gets a notice). Anything elevated goes to the owner with the exact command.
5. **Asks to the owner inside the mandate:** the room routes an owner-addressed ask whose class falls in 1-4 to the
   Steward as a §2.6 event. It answers in the room, or forwards it to the owner with a recommendation. A miss defaults
   to the owner, as today.

No other power ships. Every Steward decision that changes a rule or authority gets the §2.7 independent read before
it acts.

### 2.6 Wake events

A room sends the Steward an event for: an owner-addressed ask inside the mandate; a `push_refused` event; a required
role unseated past a grace period; a silence alarm with unstaffed work; and an OC handoff (brief refresh only, no
wake). The steward room adds the owner's direct messages and a periodic check-in at the owner's cadence. An event
carries the event, not history; the Steward's own state is durable in its `room.db`.

### 2.7 Two models (full mode)

This section describes full mode: both vendors configured and verified. A Claude-only install is a separate, gated
limited mode that this spec does not define.

The Codex primary owns continuity and routine work. **Every decision that changes a rule or authority**, every ruling
between rooms, every challenge to an OC's direction, and any diagnosis that won't close gets a second read: the
Steward starts the Claude `revw` seat with **the evidence and the question only**, and Claude answers before it
sees Codex's conclusion. When the answers differ, both go to the owner with what the difference changes and a
recommended path. The owner can also say "both of you". The reviewer seat stops after it answers.

**Until the exception-ask and second-read item of §3 makes this path live,** decisions that need it stay disabled or deferred, or use an independent
reviewer that's already governed and available. The primary never takes them alone. Routine pre-delegated work runs
under the normal gates.

### 2.8 Exceptions: overrule

A held or denied call is bound to its room's daemon, chair, generation and process (approval_overrule.py:42-64). **The
room's recorded-overrule rule holds the rule.** On a completed deny its room's OC flags, the Steward may preview the
actual call and issue one overrule through that room's own route (`/api/steward/overrule_preview`,
`/api/steward/overrule`), with no call carried out of the room. That route never covers a held call, a dismissed deny, or any secret, key,
credential, config, ambiguous or unjudged reach. For everything else the Steward writes the exception
ask (what failed, which rule, the exact action, its reach, how to recover) and sends it to the owner in its window and
by phone, naming the room and the held call. **The phone message is a notice, not an authorization.** The owner
overrules in that room's cockpit on the call's complete preview, or by replying "chimichanga" there (the reply word
the room recognizes). Then the room does what it does today: **a held original continues in place**, or **after a
completed deny, that chair retries the exact call once**. An expired or changed call is refused normally. The Steward
reports the result. It never holds, replays or retries the call itself.

### 2.9 Usage

The steward room's receipts are its own (receipts.py:130-167). From the host build on, the usage card shows the steward room's
Codex and Claude spend as one line. A cross-room per-seat sum isn't built.

### 2.10 Push

The broker's client pipe admits one Windows account for every room (pushbroker/service.py:402-406). The steward room
runs under the same task owner, and the Steward doesn't push.

## 3. Build plan

Each item takes the normal gates: focused VAL, one QCA round on the freeze, and the Desk lands it. Class for every
item: protects a user (the owner's time and their stranded rooms). Reachability comes first.

· **Steward product host and usage line.** The §2.1 host: the builtin descriptor, runtime start/stop extracted
  from `room.__main__` and `switchboard.main`, one host with both listeners, product-managed storage, shipped boot
  assets, the Codex OC seat and its boot, the Claude reviewer seat (stopped), the migration, and the usage card line.
  Walk: §2.1's acceptance, then the owner opens the Steward from the cockpit with no Create step, talks to it, and
  sees its spend.
· **The link and wakes.** The fleet-issued link credential (§2.2, no enroll or revoke step), the
  `/api/steward/event` path into existing delivery, and the room-side §2.6 triggers. Walk: a real event from a project
  room wakes the Steward while idle, while busy, and across a Steward handoff; an event without a valid credential is
  refused.
· **Briefs and reads.** `brief`, `room_read`, `room_say` and the projected `state` endpoint, with
  secret-exclusion pins: a credential under an unexpected key, nested in a payload, or inside free text is never
  served by any link payload. Walk: the Steward gives the owner a correct cross-room overview, marking reported
  versus checked versus unknown, and diagnoses one real stuck handoff without a `state\` read.
· **Seat a missing role.** Power 1 with linked receipts, the stopped-seat-start policy, and pins proving a
  caller can't add roles, permissions or launch arguments. Walk: a room with no Desk gets one seated.
· **Exception ask and second read.** The §2.8 ask and the §2.7 reviewer flow. Walk: one real rule denial
  goes through to the owner's overrule in its room, and the result is reported.
· **Check-in cadence and grace period.** The owner's settings. Walk: the owner sets both and sees a check-in
  fire.

**The pilot passes on the charter's test:** one real stuck-room incident from discovery to repair, and one real
denial through the guided exception, without the owner needing the implementation. **And it stands alone:** with any
one project room stopped, the Steward and another project room still exchange events, briefs and actions.

## 4. Deferred, with trigger and home

· **Universal-layer edits** (charter: with the owner's OK and a cross-vendor review). HOME this build plan (§3). TRIGGER the pilot
  passes and the owner asks for it.
· **Native cross-room mail.** HOME the product's cross-room mail work. TRIGGER native cross-room mail ships.
· **Standing delegated exceptions.** None ship (charter: Hard lines). TRIGGER the owner names one.
· **A per-seat usage sum across rooms.** TRIGGER the owner asks for spend by room.
· **One router for the host** (merging the two listeners' routes, health, SSE/MCP, frame origin and auth). HOME
  this build plan (§3). TRIGGER a route, auth or origin conflict between the two listeners is observed, or a later §3
  item needs one listener.

## 5. Open for the owner

1. A name. "Steward" is the working title.
2. The check-in cadence.
3. The grace period before an unseated required role wakes the Steward (proposed: 10 minutes).

## 6. Risks and limits

· **The link credential is the authority boundary.** Pins: every `/api/steward/*` endpoint refuses without a valid,
  unrevoked link bound to that room; no tool result, prompt or log ever contains the credential.
· **The field projections can lag new state.** A new field isn't served until it's named.
· **In full mode, Codex is the primary,** so day-to-day reasoning is Codex's; the Claude read covers the high-stakes calls.

*Last updated: 11-19-26 · TSaR release · TSaR · neutral-owner wording of the Steward spec · Footer rule: one line only, date · session · author · one-line summary.*
