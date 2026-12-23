---
name: sop
description: Show this seat's TSaR procedures, the targeted procedure view built on the room SOP card. Use on /sop, and when you need the steps for a room procedure (tests, denies, handoffs, who to ask).
---
# sop

Call the room tool `mcp__room__tsartools` with `view` set to `sop`, and read the answer. It is cut for your roles, room, vendor and permissions from the manual's live entries and names, per procedure, when it applies, what to refuse and where to escalate.

Add `q` (a substring of a task or its when-to-use line) to find one procedure. If the tool refuses, say so to @OC with the refusal; do not rebuild the list from memory.
