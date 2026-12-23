---
name: tsartools
description: Show this seat's TSaR capability catalog, the tasks it does with each one's exact call form, the role or permission it needs, what to refuse and where to escalate. Use on /tsartools, and whenever you are unsure how to do a room task (walks, Stew or guest help, approvals, board, canon, handoffs, tests, push).
---
# tsartools

Call the room tool `mcp__room__tsartools` (no arguments for the catalog) and read the answer. It is cut for your roles, room, vendor and permissions from the manual's live entries, so it is always current; a list in your boot file can be older.

· `view`: `tools` (the catalog, the default), `sop` (the procedure view) or `quickref` (the few rules that bite most).
· `q`: a substring of a task or its when-to-use line, to find one entry.

Use the call form an entry gives exactly. An entry's `refuse` line is what you must not do, and its `escalate` line is where that goes. If the tool refuses, say so to @OC with the refusal; do not rebuild the list from memory.
