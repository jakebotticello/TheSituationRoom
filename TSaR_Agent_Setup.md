# Setting up TSaR on your Windows PC: a guide for your coding agent

**Rules for you, the agent.**
· **The window.** Use Windows PowerShell 5.1, in ONE console window the whole way through both parts, under the person's own normal account. Every command runs in it, the sign-ins included (`claude`, `codex login`, `gh auth login`): you start each one there, and the person completes it in their own browser. Don't run setup as administrator and don't switch users; where an installer needs it, Windows asks the person to approve. The only other console is step 7's check, which you close before going back. Step 5 also starts the cockpit's setup as a hidden process; it needs no window, and step 13 reads its result. TSaR's cockpit (step 13) is a GUI window, not a console, so it doesn't count as one. If the original window is lost, its variables are lost with it: STOP, ask the person for their answers again, set and print each value again, and only then go on.
· **The blocks.** Run each block in its order, with its options as written. The lines that set `$src`, `$u`, `$docs` and `$tz` hold example values: substitute the value the person approved, never type angle brackets, and print each value before you use it. Every other line runs as written, including the computed values, the PATH line and the version pin.
· **One rule for every failed check.** After each step, check the result against the line that follows it. An error the step doesn't name as an expected case, an expected result that is missing or different, an approval the person declines, or a wait that runs out means STOP: show the person the exact output, agree the remedy with them, and only then go on. A named refusal from TSaR is the product naming the cause; never work around it. Where a step says a result may be partial or unknown, don't retry.
· **Only the person does these:** approve Windows prompts; complete the Claude Code, Codex and `gh` sign-ins you start, then tell you each is done (you wait for their word); approve each canon file's text (step 9); decide any `--replace` (step 10); approve Claude's external-import prompt if it appears, and click Start TSaR (step 14). Never paste a token, code, key or account name anywhere.

## Read in this order

Read Part 1, then Part 2, in order. Every step depends on the ones before it.

| § | Step | File |
|---|---|---|
| 1 | What TSaR is; FULL and LIMITED review | `TSaR_Agent_Setup/Part-1.md` |
| 2 | Tell the person what is coming; the five questions Q1–Q5 | Part 1 |
| 3 | Install Python (and the PATH line used after every installer) | Part 1 |
| 4 | Install Git for Windows | Part 1 |
| 5 | Get TSaR into `C:\TSaR` as a git repository on `main`, and start the cockpit's setup | Part 1 |
| 6 | Claude Code, then the person signs in | Part 1 |
| 7 | Codex (only if Q1 was yes) | Part 1 |
| 8 | GitHub CLI (only if Q5 was yes) | Part 1 |
| 9 | The person's universal canon (Q3) | `TSaR_Agent_Setup/Part-2.md` |
| 10 | Seed the machine, then pin Codex | Part 2 |
| 11 | Install and start the host | Part 2 |
| 12 | The canon tool for Claude (and Codex) | Part 2 |
| 13 | Open the cockpit window (required) and check the clock | Part 2 |
| 14 | The first room, on the person's own TSaR clone | Part 2 |
| 15 | Check it is working | Part 2 |
| 16 | If something refuses, and what this does not cover | Part 2 |
