"""P54-5 (orch#536): the plain words the Create Room page shows for each step. The step bodies keep their own raw reasons (the page prints them
dim under these); this module only names a step, says in one line what it does, and says what a waiting step is waiting on and for how long.
Nothing here reads state: create_flow.view passes in what it knows and takes strings back."""

# step -> (title, one line). Same keys as create_flow.STEP_NAMES: test_create_copy pins that, so a new step cannot ship without words.
STEPS = {
    "check": ("Checking your form", "Making sure the name and options are allowed."),
    "scaffold": ("Setting up the project folder", "Adding the canon folder and starter files."),
    "git": ("Setting up git", "Setting your git name, email and first commit in the folder."),
    "registry": ("Registering the room", "Giving the room an id, a port and its seat list."),
    "trust": ("Trusting the folder", "Telling Claude this folder is yours to work in."),
    "task": ("Starting the room", "Asking Windows to launch the new room's program."),
    "boot": ("Waiting for the room to wake up", "The new room is starting and being given its keys."),
    "seats": ("Starting the team", "Bringing up the OC and the other seats; the OC reads its canon first."),
    "guest": ("Inviting a guest", "Waiting for the guest to take its join prompt."),
    "remote": ("Creating the GitHub repository", "Making a private repo under your account."),
    "push": ("Pushing the first commit", "Sending the first commit to GitHub; this needs your tap."),
    "card": ("Writing the starter card", "The OC is asked to fill it in, then it is reviewed."),
    "verify": ("Final check", "Confirming the OC read the right canon, the seats are up and the card is reviewed."),
}

# create_steps.Boot's reason while the new room has not issued its keys yet: the one wording that is a normal wait, not a fault.
BOOT_NOT_ISSUED = "the credentials and Steward link are not issued yet"
BOOT_LATE_S = 360          # a boot that has waited this long (a demo boot took 4-5 minutes, orch 1482860) gets the "check the task" line
# The reasons that really wait on the person, by the step bodies' own wording (push_step APPROVAL and NO_CREDENTIAL, guest_step's join wait). Any other
# guest or push wait (the broker has not finished, a read or a poll) is not on the user and shows its raw reason alone.
WAITS_ON_YOU = {"guest": ("waiting for guest",), "push": ("approval pending", "the owner has no enrolled credential")}
# The steps that wait on the new room's own work, each with what it waits on. Every Resume and every daemon start arms a fresh watch window, so a
# line here promises a window per watch and never time left for the step: a step that needs a person ends the watch sooner.
WAITS_ON_WATCH = {"seats": "Waiting for the seats to finish booting",
                  "card": "Waiting for the OC to fill in the starter card and REVW to review it",
                  "verify": "Waiting for the final check: first anchor, seats, card, remote head"}


def hint(step, reason, elapsed_s, watch_s, paused):
    """-> the line for a WAITING step, or None when the step's own reason is the thing to read. `elapsed_s` is None for a record that has no
    `since`; `watch_s` is the flow's watch window; `paused` is a flow whose watch ended or whose start-now is off."""
    if step == "boot":
        if not (reason or "").startswith(BOOT_NOT_ISSUED):
            return None                                # a failed read or a pair that is really not valid keeps its own wording
        if elapsed_s is not None and elapsed_s >= BOOT_LATE_S:
            return "Taking longer than expected: check the room's task on the Projects page, then Resume."
        return "A new room usually takes several minutes."
    if step in WAITS_ON_YOU:
        return f"Waiting for you: {reason}" if isinstance(reason, str) and reason.startswith(WAITS_ON_YOU[step]) else None
    if step in WAITS_ON_WATCH:
        minutes, why = round(watch_s / 60), f"{WAITS_ON_WATCH[step]}: {reason.rstrip('.')}." if reason else f"{WAITS_ON_WATCH[step]}."
        return (f"{why} The watch on the whole setup has ended; Resume continues it." if paused        # a step that needs a person ends the watch early: no elapsed time is claimed
                else f"{why} The room checks for up to {minutes} minutes at a time, and pauses sooner when it needs you; Resume continues it.")
    return None
