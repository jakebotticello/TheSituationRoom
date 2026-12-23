# The Situation Room: what it is, and how to start

The Situation Room (TSaR) is a coding team that runs on your own Windows PC. Instead of one AI assistant in one terminal, you get a **room**: a project folder, one or more assistants (Claude, Codex or both) with jobs, and a window where you can watch them, talk to them and tell them to knock it off.

Installing it is covered at the bottom, under [START HERE](#start-here). If you only read one part, read that one.

See the [Z.2 release notes](release_notes_v2.md) for changes since the Z.1 release.

## How it works

- **A room is one project.** It has its own folder, its own assistants, its own message log and its own port on your PC. Rooms run in the background, so closing the window isn't how you stop one: use **Stop** in Projects.
- **Each assistant sits in a seat with a role.** The one you talk to most is the **OC** (it shows up as `orch`): it plans, makes the calls and hands out work.
- **Seats talk through the room, not through you.** Messages, questions and reports go into the room's log, where you can read all of it.
- **The rules sit in front of the keyboard.** Every command and file change an assistant tries is judged by the room's rules: allowed, refused, or held for an answer.
- **Canon is the project's long-term memory.** These are plain Markdown files in your project's `canon` folder: the rules and decisions each assistant reads when it starts.
- **It's local.** The rooms and their files live on your PC. The assistant you chose still sends its requests to its own vendor, the same as it always does.
- **It spends your subscription.** Every seat is a real assistant. A bigger team gets more done and burns through your usage faster.

## Where to click

### The console (the first thing you see)

The left rail has three places:

- **Console:** the room that's running. If none is, it tells you to start one from Projects.
- **Projects:** every room, in a list. Use **Open** for a running room and **Start** for one that's down. **Manage** has controls such as **Stop**, **Restart**, **Park**, **Hide** and **Unregister**. **Stop** asks for confirmation and stops every seat in the room. **Park** also stops the room and keeps it down until you click **Wake**.
- **Steward:** see below.

### Inside a room

Pick a room from the list at the top, or press **Open** in Projects. The OC's conversation is where you type. The left side has:

| Click | What you get |
|---|---|
| **Dashboard** | The overview, including the conversation with the OC |
| **Workroom** | Every seat's feed side by side |
| **Updates** | What happened while you were gone |
| **Decisions** | Things waiting on you |
| **Tests** | The test board |
| **Messages** | The room's message archive |
| **Build** | The build board: what's done and what's left |
| **Projects** | The room list, from inside a room |
| **Steward** | The Steward, from inside a room |
| **Code Map** | A map of the project's code |
| **Roster** | Who's seated |
| **Broadcast** | Send one message to the team |
| **Settings** | Appearance, layout and the room's options |

There's also a three-way switch:

- **Live:** the normal setting.
- **Away:** you stepped out. If the room goes quiet with work still open, it can wake the OC. Idle rooms back off.
- **Dormant:** nobody gets woken up. Send a message yourself and the room goes back to Live.

## Who's the Steward?

The Steward is the part of TSaR that sits above the rooms and looks after them. Its page has a **Steward agent** card: when the Steward is up, **Open the Steward's window** takes you there, and you talk to it the same way you talk to an OC. If it isn't up, the card says so and why.

## What a room looks like

**The starter room** that Setup gives you has exactly one seat: the OC. That's on purpose. It's cheap, and it's plenty for asking questions about the code and trying things out. Because there's no reviewer, it skips the review of its starter "anchor card" (a short summary of the canon) and simply reads the full files.

**A typical working room** is a team:

| Seat | Job |
|---|---|
| OC (`orch`) | Leads. Plans, decides, assigns work, talks to you |
| DESK | The one seat that commits and pushes |
| REVW | Reviews the OC's decisions and designs |
| VAL | Decides which tests get run, and reports the results |
| QCA | Reads the code for quality: bloat, duplication, mess |
| ENG | Builds. Added when there's building to do |

With **Both** assistants, the reviewer runs on the other vendor from the OC, so one model isn't grading its own homework. With one vendor, the reviewer uses a different model from the same vendor.

## Starting a room on your own project

You don't need GitHub for this. Go to **Projects** and find **Create a room**.

1. Under **Project type**, pick one:
   - **New empty folder:** point it at a new or empty folder. TSaR builds the project there.
   - **Existing Git root** (picked already): point it at the root folder of a Git project you already have. TSaR keeps your files and adds only the setup files that are missing (`CLAUDE.md`, `AGENTS.md`, the `canon` folders and a few `.gitignore` lines).
2. Under **Local or GitHub**, leave **Local only** picked. It needs no GitHub sign-in, and an existing project keeps its own origin and Git identity.
3. Fill in **Display name** and the project folder (the full path). **Arc**, and **Canon foundation** (shown for an existing project), are optional; if you don't know what they are, leave them blank.
4. Under **Seats and Startup**, tick the team you want. **DESK**, **REVW**, **VALI** and **QC_A** start ticked. Untick them all for a one-seat room with just the OC.
5. Leave **Start the room now** ticked and press **Create**.

**Create progress** shows each step. When it says **Room ready: every step finished.**, press **Open** on the new room's row.

A room with a reviewer has one extra wait: the OC writes the starter anchor card and the reviewer checks it before setup counts as finished. It carries on by itself. If it ends up **Paused**, press **Resume**.

**Want a GitHub remote too?** Pick **Create a private GitHub repo** instead. That path needs the GitHub CLI (`gh`) signed in and a TSaR push account. Setup installs neither, and setting up a push account needs a Windows administrator. The repo it creates is private.

---

# START HERE

## What you need

- 64-bit Windows 11. Windows 10 version 1809 or later may work, but isn't tested.
- A Claude subscription, a Codex subscription, or both.
- An internet connection for the first setup.
- A Windows profile folder name made of plain English letters, digits and punctuation. Spaces are fine.
- Git, to clone this repository.

## Install

1. Clone this repository with `git clone` (the exact command is in `README.md`). Don't use **Download ZIP**: Setup needs a real clone.
2. Open the folder and double-click `Setup.exe`. It stays where it is. Don't copy it somewhere else.
3. Pick **Claude**, **Codex** or **Both**.
4. Click through. Setup doesn't ask for administrator rights.
5. On the last page, leave **Open TSaR** ticked.

## What gets installed

Every download is checked against a pinned fingerprint before it's used.

| What | When | New copy, or yours? |
|---|---|---|
| WebView2 runtime (draws the window) | Setup | Yours if you have it. Installed if you don't |
| Python 3.13 | Setup | TSaR's own private copy. If you've already installed Python 3.13 just for your account, Setup stops and changes nothing |
| Time-zone data | Setup | A bundled fallback when Python has no time-zone data |
| Git | Setup | Your Git for Windows if it works (Git Bash included). Otherwise a private portable copy |
| Python packages | Setup | A pinned set, for TSaR's Python and for a `frame\.venv` folder inside your clone |
| Code Map runtime | Setup | Downloaded once and cached |
| Codex command line, about 200 MB | Setup, only for **Codex** or **Both** | TSaR's own copy, even if you already have one |
| Claude Code, about 400 MB | When TSaR first connects Claude, after the window opens. Only for **Claude** or **Both** | TSaR's own copy, even if you already have one |

TSaR's program files go in `%LOCALAPPDATA%\Programs\TSaR` and its data in `%LOCALAPPDATA%\TSaR`. You get a **TSaR** entry in the Start menu. Your PATH is left alone.

If another app is using a default TSaR port, Setup picks an available port. It reports the chosen ports and saves them for the next launch or update.

## How long it takes

Earlier Windows Sandbox runs spent about **9 to 11 minutes** in Setup. **Installing Python** took most of that time and can sit on the same step for several minutes.

What changes that number:

- A slow connection makes the downloads longer.
- Things you already have (Git, WebView2) and things already installed from an earlier run are skipped.
- **Codex** or **Both** adds the Codex download during Setup. **Claude** or **Both** adds the bigger Claude download afterwards.

First sign-in and room startup happen after Setup. The Projects card shows which step the room is waiting on.

## What to expect

1. **The Situation Room** opens on Projects with a **Set up TSaR** card while setup is still in progress.
2. Your browser opens the vendor's own sign-in. Finish it there. Already signed in on this Windows account? TSaR goes straight on. No sign-in page? Press **Connect** on the card.
3. The card moves along by itself: it waits for your assistant, then says **Starting your TSaR room…**
4. With **Both**, the room starts once Claude is connected. Connect Codex from the card whenever you like.
5. The card says **Your TSaR room is running.** If TSaR sees the room start while Projects is open, it can open the room view for you.

There's no project to create and no Start button to hunt for: the starter room is called **TSaR**, and it works on the clone you installed from.

## When to click Open

If you stay on Projects after startup, find **TSaR** in the room list and click **Open**. The button appears once the room is running.

Then say hello. Ask it to explain the window, or ask it a question about the code in your clone.

## If something goes wrong, or you want out

`README.md` lists what each Setup message means and what to do about it. It also covers updating (`git pull`, then run `Setup.exe` again), adding the second assistant later, and uninstalling.

If Setup finishes and the cockpit fails to open, the Windows WebView2 runtime can be the cause. Include the startup step or error line with personal paths removed when you [open an issue](../../issues).
