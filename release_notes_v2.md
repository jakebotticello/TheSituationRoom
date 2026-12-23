# TSaR Z.2 release notes

Changes since the Z.1 release. For setup and a tour of the cockpit, see [Summary and Start Here](SUMMARY_AND_START_HERE.md). [Z.1 release](../../commit/376a3990ecf52efe6d78314909cbb4a657a953b1)

## Install and first launch

- Setup picks available local ports when its defaults are occupied. It reports the ports, saves them, and reuses the saved pair on later runs.
- TSaR includes fallback time-zone data and checks it before selecting the install. The launcher log names the recorded Python path if it cannot start that interpreter.
- Code Map runtime downloads retry through Windows' own TLS verification when Python rejects the server certificate. The downloaded archive and executable still have to match their pins. Install checks the runtime cache before selecting a new version, and a failed preparation leaves the current selection in place.
- Setup recovery messages give steps a friend can take, such as retrying Setup or opening a GitHub issue. The cockpit keeps checking for a ready page during first launch and recovery, and reloads the current page when it needs to recover its display.
- A fresh machine can display an empty Projects list before it has a room registry. Creating the first room writes that registry as part of the same operation. The native cockpit can create and start a local room through the same Projects flow used for later rooms.

## Projects and room lifecycle

- **Park** stops an eligible room and its seats and keeps it down until **Wake**. Projects shows when it was parked, and the room checks for active work and pending actions before allowing the park. Incoming deliveries can wait for the room to wake.
- Project rows show their state and installed build. Room lists use a lighter status check so opening Projects, choosing a room, and checking the Steward's room list need less waiting.
- **Create Progress** explains each step in plain language, shows which step needs attention, and keeps prior creates in **Create History**. The local-only path works with either a new empty folder or an existing Git root.
- Eligible rooms can recover their OC after TSaR restarts. An OC that repeatedly exits gets a limited number of automatic recovery attempts.
- The Steward page shows its service status and settings, and names reads it could not complete. Seat recovery status is visible in the Roster and Steward views.
- A Codex guest can join with its own app thread ID to receive a room-mail wake. The room reports whether it armed the wake and sends one nudge for an unread batch. It checks for a queued wake before retrying a request that timed out.

## Cockpit and reporting

- Each room's selected color carries across its console surfaces. Light and dark appearance also follows into the Projects and Steward views.
- The room list uses two columns when both cards fit. The dashboard, Roster, Conversation, Huddle, and other pages have revised spacing and labels. The left rail can collapse on shorter windows, and the Settings guest list scrolls within its card.
- The Project card can select milestones above the phase list. The Phase card scrolls within the dashboard header. Role chips show the short seat names.
- Roster cards show each seat's status with its **Details**, permissions, and available start or resume actions. A seat that cannot be released shows the reason.
- **Updates** shows what changed since your last check. Its refreshes avoid piling up slow requests, and dismissed test failures leave the Updates summary.
- Conversation headers show the time and, where available, the turn, generation, and message number. Owner messages are visually distinct from OC replies. Conversation and Activity return to the newest entries on resize or refocus.
- Failed test rows can be dismissed with a reason and restored with **Undo**. Dismissals apply to that result and expire when a new result replaces it. The dashboard, Tests badge, and board use the same attention count. A test run can finish and report after it has been backgrounded.
- **Agent Hours** counts measured working time, including supported Claude turns and measured tool calls. The card gives clearer totals during startup. **Away** backs off its quiet-room wakes when the room has no open work.
- Reviews show readable source-review rows, and the landing check requires the corresponding source review. Routine compaction handoffs stay out of the owner's Decision Desk.

## Sign-in, billing, and GitHub

- **Settings → Logins** shows sign-in state for Claude, Codex, GitHub, Supabase CLI, and Railway CLI. It opens the service's own sign-in window. Refresh checks the result.
- **Settings → API keys and billing** sets keys for the Windows user and chooses subscription or API billing per vendor for new launches in that room. API billing supports headless and stream Claude seats and Codex app-server seats. Interactive terminal seats use subscription billing.
- **GitHub Push Accounts** lets you enroll and reuse broker-managed SSH accounts for GitHub owners. For a project that creates a private GitHub remote, the form asks for the matching push account as well as an active GitHub CLI sign-in.
- Teams can fetch through the broker for their bound repository. Push requests use the broker's approval controls in the cockpit and on Telegram. A failed poll keeps the last-seen pending requests visible and read-only until the broker answers again.
- Eligible push grants survive a restart when the broker can revalidate their original scope and expiry. Old push-bundle files are swept separately so a cleanup problem can be reported without obscuring a push result.

## Seat tools and cleanup

- The Instruction Manual generates a tools list and quick references for each seat at boot. Seats can open the current catalog with `/tsartools` and their procedures with `/sop` where the session supports slash commands. The room tool offers the same views.
- An ordinary turn-end reply appears in Conversation. Direct owner messages are reserved for urgent alerts and replies the owner requested. Decisions go through the room's question flow.
- Scratch closeout can list tracked references to files in an item's scratch folder. It distinguishes files to keep, references to review before moving or removing a dependency, and disposable items to trash after review.
- The team's claim tools can surface unfinished claims and record a decision to release one. Compaction handoffs give a seat a path it can write, and Claude launches use the selected context window for compaction whether a seat is idle or busy.
- Oversized tool commands that need review enter the normal approval flow. The room recognizes more routine read-only worktree and file checks.

## Code Map and resource use

- **Repository Overview** and map details have clearer labels. The map limits the memory used by its index cache, releases idle language-server slots, and reads file changes in batches.
- Imported and shared boards display a placeholder for interactive drawings. Drawing blocks from those boards are blocked from being pasted into a board where they would run. Large shares are refused with an explanation.
- The cockpit creates panel views as needed and releases Roster cards when they leave the view. The runtime releases stopped Codex seats and keeps more old mail and Decision Desk history on disk.
- Room switches avoid extra state and history scans. Status refreshes have separate read paths from long-running history work, and reconnect and recovery keep the cockpit on the room you just opened.

## Update and known issue

Run `git pull` in your TSaR clone and then run `Setup.exe` from that folder. New users can choose Claude, Codex, or Both and finish the provider sign-in in the browser. TSaR starts the bundled room when its first provider is ready.

One clean Windows Sandbox reported WebView2 installed and failed to load the cockpit. Sign-in, seat startup, and room creation passed in that test after using a temporary Microsoft WebView2 runtime. The regular Setup flow uses WebView2 registered on the PC when it finds it. If you see the same startup error, include the step or error line with personal paths removed in a [GitHub issue](../../issues).
