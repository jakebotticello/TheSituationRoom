# Delete Broker SOP

Permanent deletion of `trash/` entries is the owner's one answer. This applies to every room and every seat.

**The flow**
1. A Delete-ticked seat moves what it wants gone into `trash/` with the `trash` tool (`source=<path>`). That is recoverable and stays free.
2. A Delete-ticked seat that is **not** the Desk asks its Desk: `trash op=request names=[...]` (or `"all"`). The Desk gets a say with the names.
3. A Delete-ticked **Desk** files it directly: `trash op=empty names=[...]` (or `"all"`).
4. The room shows the owner ONE request, two ways: a Decision Desk item with the full list and sizes, and a phone message with Approve and Deny buttons. On the Desk item the owner chooses `approve` or `deny` (the only two choices offered on delete requests and rules; any other answer is refused with a 400 and the request stays pending). The first answer wins; the other is refused as "already decided".
   One request is one Desk item, however many entries it lists. Its face shows the count and total size; the full list of names and sizes, the exact entries filed, sits behind a labelled control on the same item, which tells the owner to open it before they approve. Only a list too large to show at all (over 100,000 characters) is refused by name, never cut, and the Desk files it in smaller batches. The phone shows the first 12 names at any size; the Desk item carries them all.
5. On Approve the room deletes exactly the listed names. Entries added to `trash/` later wait for the next request. A listed entry that changed since the ask (file count, bytes or newest mtime) is kept and named in the receipt.
6. The receipt (a say to the requester and the phone) says "deleted N of M" and names the first eight entries that were not fully deleted, with their reasons (the count is always exact). A folder that failed midway is reported as PARTLY deleted (some files may be gone), never as untouched. `trash prune` is a dry run only; no seat executes one. Deny, no answer in 24 hours, or a restart-surviving stale request deletes nothing.

**No shell delete, for any seat.** `rm`, `del`, `Remove-Item` and a patch delete are refused by the room. An unticked seat can neither move into `trash/` nor request a delete.

**Fences, always:** a link or junction, anything named or holding `.git`, and any git-tracked path are never listed. A tracked delete is a git change: send it to the Desk's normal commit flow.

**The one `.git` exception: a folder Create built new.** Two routes may move that create's project folder into the Steward workspace's `trash/`:
· **Discard** of a failed or stuck create, only when no push was ever recorded (an old receipt proves that only when its push step is absent, pending or skipped with no echo and no tip).
· **Unregister** of a room a create made and finished green, pushed or not. Unregister retires the create, and the retire refuses unless the registry row is gone, the registry step's recorded room is this create's, the room home carries this create's stamp and the cleanup confirms.
Either route moves the folder only when all of these hold:
· the folder's BOOT.md is stamped with this create's id;
· the create built it new (an existing repo the create filled is never moved);
· the discard or retire finished clean;
· a fresh registry read, taken before every move, shows no registered room on that project folder. A registry that won't read refuses.
A folder already provably gone is recorded `gone`, and that is final. The Discard or retire proves the receipt's half. The trash broker re-checks on its own the BOOT stamp and the folder's tree (no link, nested `.git`, secret, config surface or overlap with a protected path), and writes a manifest (`trash/.created/<entry>.json`) before the move. That entry is the only `.git`-holding entry the broker lists and deletes: the manifest and the folder's stamp must both match when the request is filed and again when it executes, and every other `.git` entry stays refused. The Discard files that one entry's delete request itself (no Desk seat, and no general Delete power for the Steward), and permanent deletion is still the owner's one answer per folder, as in steps 4-6. A request already filed for that folder is final whatever its outcome; a repeat Discard never re-asks. If filing fails, the folder still moves and the receipt says no request was filed and why.

**A retired room home.** When a retire finishes clean, the room files one delete request for that room's home. The home is deleted in place, never moved to `trash/`, and its `state\` and `chairs\` stay fenced by the registry's `retired_homes` until then. The request is filed only when the home is the default home of a room under the product's rooms folder (never the Steward's), a plain folder reached through no link, listed in `retired_homes` with no live row on it, and stamped with this create's id at its root. The tree is measured by names and sizes alone; only the root `create.json` stamp is opened, for the ownership proof. The same proof runs again before the delete: a home that grew, became live, left `retired_homes` or lost its stamp is kept and named in the receipt. There is one request per home and create, ever; a repeat returns the existing request, and a later create on the same path gets its own. A refusal is named, and a repeat tries again. Permanent deletion is the owner's one answer, as in steps 4-6.

**The wall.** The room's rules are the wall; this flow is the one audited path. It is not an operating-system lock.

**Standing cleanup rules.** For routine cleanup the owner approves a rule once and it runs with no further tap. The Desk files it: `trash op=rule folder=<one exact project-relative folder> days=<age> glob=<file-name pattern> every_h=<cadence in hours> cap_files=<n> cap_bytes=<n>`. The owner gets one Decision Desk item and one phone message that spell the rule out in words, with a dry run of what it would delete today. Approve (the phone button, or the `approve` choice on the Desk item) activates it; Deny (the phone button, or the `deny` choice) declines it. The Desk item takes only approve or deny; any other answer is refused.
· A run deletes regular files in that folder older than `days` whose names match `glob`. It never touches a `.git`, a link or junction, a git-tracked file, or the repo root, rule or no rule.
· A run that would exceed its cap deletes NOTHING and says so; the Desk then files a one-off request or a new rule.
· Every run posts a receipt naming what it deleted and the rule hash (the sha256 of the rule's fields), so a run is bound to the rule the owner approved. Changing any field is a new rule and a new approval.
· Revoke: the Revoke button on any receipt or approval message, or `trash op=revoke id=<rule id>` by any Delete holder. Revoking only reduces power, so it needs no tap.
· Rules and their last-run times live in the room's state file and survive a restart.

**Where it lives.** `room/deletes.py` (requests) and `room/prune_rules.py` (rules); both keep their records in the room's state files, so a daemon restart keeps them. The Create-made folder path is `trash.move_created` and create_discard's folder step (`discard` and `retire`); the retired-home request is `Deletes.file_home_once` and create_discard's home step.
