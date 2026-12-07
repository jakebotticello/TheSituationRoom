---
type: canon
description: First-run checklist for a new room: the steps Create Room runs, what each needs from the person, and what stays outside the flow
status: living. Step bodies were read in the source; nothing here was run on a fresh machine
generated: { by: TSaR, at: 2026-11-19 }
---
# New room checklist

The list of what must be true before a new room's seats can work. The owner's one action is filling the Create Room form
in the Projects console; the product runs the steps below in order, records each outcome, and reads green only after the
last one. **The goal is for every step to read done with no hand fix.** A step found by a new room's failure is added
here the same turn, with the room that found it. Tags: **[UNK]** nothing proves it on a fresh machine; **[SRC]** read in
the source. Nothing in this file was run.

## 1. The steps Create Room runs, in order [SRC room/create_flow.py STEP_NAMES, room/create_steps.py]

| # | Step | What it does | Needs from the person | Fresh-machine proof |
|---|---|---|---|---|
| 1 | check | validates the form (`scaffold` is true or false; the display-name limit) before any folder is built | the form | [UNK] |
| 2 | scaffold | for a new or empty folder: drawers, `git init`, `.gitignore`, boot skeletons (BOOT.md, Project_Canon, Infrastructure), CLAUDE.md, AGENTS.md, the changelog README, the canon group; an existing repo gets only what is missing, nothing overwritten | project folder; "new project" or an existing repo | [UNK] |
| 3 | git | the repo's local `user.name` and `user.email`, `origin`, and a root commit on `main` when it has none (an existing identity is kept) | git name and email; GitHub owner and repo | [UNK] |
| 4 | registry | the room's registry row: id, arc, port, `room_home` under the product's rooms folder, `canon_foundation` | display name; arc (optional) | [UNK] |
| 5 | trust | writes Claude's folder-trust keys for the project root into the Claude config file, before the room's first seat starts | none | [UNK] |
| 6 | task | the room's run task and its restart helper | none | [UNK] |
| 7 | boot | the room's daemon starts and its OC boots; a room takes about 2.5 minutes to bind | none | [UNK] |
| 8 | seats | starts the roster the registry seeded (OC first) and waits for each seat's boot ack from the project's foundation | roster preset (on by default) | [UNK] |
| 9 | guest | when the form names a guest: adds it, hands one join prompt, waits for the join and the armed wake; no guest means skipped | optional guest name and thread | [UNK] |
| 10 | remote | the GitHub repo: private, empty, stamped for this create; never switches the `gh` account | the owner confirms the `gh` login the form showed | [UNK] |
| 11 | push | the first push of local `main`, through the room's own push client and the broker's grant | the broker's approval tap | [UNK] |
| 12 | card | writes the room's starter anchor card and stays `waiting` until the new room's OC and reviewer have reviewed it | none | [UNK] |
| 13 | verify | names any step with no body or no green outcome; the flow cannot read green without every step | none | [UNK] |

A step that cannot finish records its reason and a Resume; a Create started with "start the room now" off is a paused
partial, never green.

## 2. What stays outside the flow

Read from the earlier snapshot of this list; each is [UNK] until a first run shows it:

· **A GitHub owner's key for the broker.** One key per owner, enrolled once in an elevated shell. Without it the push
  step cannot finish. [UNK]
· **Seat permissions the build needs:** the Desk's Config Edit, the delete-broker tick, per-seat grants, granted by the
  owner or by the room's reviewed grant path. [UNK]
· **Config surfaces** (CLAUDE.md, AGENTS.md): the OC's direct writes are denied by design; the OC stages drafts and a
  Config-Edit Desk copies them with a hash compare. [SRC room/rules.py]
· **Permission rules:** one global `room/rules.toml` for every room; nothing per project. Whether a new project needs
  its own lines shows on its first walk. [UNK]
· **Telegram and Chrome profile:** not part of the create path. [UNK]
· **Out of scope for room creation:** app provisioning (databases, hosting, DNS, TLS, provider environment), project canon
  authoring, scope intake and the build ledger's contents are project work.

## 3. Prompts the owner may see

The form's GitHub login confirmation (remote step), the broker's first-push approval (push step), and an elevated
key-enrollment command for a new GitHub owner. Nothing else should ask. [UNK] that this holds on a fresh machine.

## 4. Done

A new room is usable when all of these are true: the registry row and run task exist; the OC acked its boot; the first
anchor names the project's own foundation files; the roster is seated and acked; the repo has a root commit under the
form's identity with `origin` set; the starter card is reviewed; and the first push is accepted with the remote head
equal to the pushed commit. Each step echoes its own outcome (done, kept, or failed with the reason).
