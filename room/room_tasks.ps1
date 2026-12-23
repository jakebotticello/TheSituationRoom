param(
    [Parameter(Mandatory)][ValidateSet('status', 'status_batch', 'ensure', 'start', 'launch', 'stop', 'restart', 'launch_restart', 'helper_state', 'activation_preflight', 'proof_batch', 'created_snapshot', 'migrate_tasks', 'remove_tasks', 'action_forms')][string]$Action,
    [string]$Id,
    [int]$Port,
    [string]$RoomHome,
    [string]$ProjectDir,
    [string]$FromHome
)
$ErrorActionPreference = 'Stop'

function Select-Room([string]$roomId, [int]$roomPort, [string]$homePath) {
    if ($roomId -cnotmatch '\A[a-z][a-z0-9_]{0,63}\z' -or $roomPort -lt 1 -or $roomPort -gt 65535) {
        throw 'Invalid registered room id or port'
    }
    $script:Id = $roomId
    $script:Port = $roomPort
    $script:RoomHome = $homePath
    $script:taskName = if ($roomId -ceq 'tsar') { 'TSaRRoom' } else { "TSaRRoom_$roomId" }
    $script:restartTaskName = $script:taskName + $(if ($roomId -ceq 'tsar') { 'Restart' } else { '_Restart' })
}
if ($Action -notin 'status_batch', 'proof_batch', 'created_snapshot', 'action_forms') { Select-Room $Id $Port $RoomHome }
$script:restartClock = if ($Action -eq 'restart') { [Diagnostics.Stopwatch]::StartNew() } else { $null }

# Diagnostic trace: retire after D43 identifies and fixes the slow restart step (oc g213, room:237701).
function Report([string]$step) {
    if ($Action -eq 'restart') {
        $elapsed = $script:restartClock.Elapsed.TotalSeconds.ToString('F1', [cultureinfo]::InvariantCulture)
        [Console]::Error.WriteLine("restart ${Id} +${elapsed}s: $step")
    }
}

function Task { Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue }
function Listener {
    @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique)
}
function RoomState {
    $script:probeSource = $null
    $script:probeBootId = $null
    $pids = @(Listener)
    $task = Task
    $result = [ordered]@{ id = $Id; port = $Port; up = $false; occupied = ($pids.Count -gt 0);
                          pid = $null; boot_id = $null; code_ref = $null;
                          task_state = $(if ($task) { [string]$task.State } else { 'Missing' }); error = $null }
    if ($pids.Count -gt 1) { $result.error = "port $Port has multiple listeners"; return $result }
    if ($pids.Count -eq 1) {
        $result.pid = [int]$pids[0]
        try {
            $script:probeSource = '/api/identity'
            try {
                $state = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/identity" -TimeoutSec 20
            } catch {
                if ([int]$_.Exception.Response.StatusCode -ne 404) { throw }
                $script:probeSource = '/api/state fallback'
                $state = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/state" -TimeoutSec 20
            }
            $script:probeBootId = $state.boot_id
            if ($state.room_id -ceq $Id) {
                $result.up = $true; $result.boot_id = $state.boot_id
                if ($script:probeSource -ceq '/api/identity') { $result.code_ref = $state.code_ref }
            }
            else { $result.error = "port $Port reports room_id '$($state.room_id)', expected '$Id'" }
        } catch {
            $result.error = "port $Port answered without a readable room identity: $($_.Exception.Message)"
        }
    }
    return $result
}
# The command line of a room's daemon, end-anchored so `-m room.testrun`, `-m room.switchboard` and another room never match.
# tsar has two forms: the checkout task's `-u -m room` and the installed launcher's `-u -m room --room tsar`.
function DaemonPattern([string]$roomId) {
    if ($roomId -ceq 'tsar') { return '-u\s+-m\s+room(\s+--room\s+tsar)?\s*$' }
    return '-u\s+-m\s+room\s+--room\s+' + [regex]::Escape($roomId) + '\s*$'
}
function MatchingDaemons {
    $pattern = DaemonPattern $Id
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -match $pattern })
}
function AssertCount([int]$expected) {
    $found = @(MatchingDaemons)
    if ($found.Count -ne $expected) {
        throw "room $Id has $($found.Count) matching daemons; expected $expected"
    }
}
function AssertRunning($state) {
    $found = @(MatchingDaemons)
    if ($found.Count -ne 1 -or $found[0].ProcessId -ne $state.pid) {
        throw "port $Port is not owned by the one room $Id daemon"
    }
}
function AppRoot {
    if (-not $env:LOCALAPPDATA) { throw 'the installed runtime needs LOCALAPPDATA' }
    Join-Path $env:LOCALAPPDATA 'TSaR\app'
}
# The room's log file: tsar's comes from its registered project_dir (-ProjectDir, the rooms.json row), never from where this script
# runs: an installed copy would otherwise build a different "exact" form.
function RoomLog {
    if ($Id -ceq 'tsar') {
        if (-not $ProjectDir) { throw "room $Id has no registered project_dir (rooms.json missing?); its installed task form cannot be recognized" }
        return (Join-Path $ProjectDir '_scratch\room.log')
    }
    Join-Path $RoomHome 'room.log'
}
# P49-24: the one exact action an installed-runtime room task has is the compiled launcher, app\tsar_launch.exe. The pre-exe form (wscript.exe
# on app\run_room.vbs) is the MIGRATION SOURCE only: EnsureTask rewrites it, ActivationPreflight and RemoveTasks accept it.
function InstalledTaskAction {
    $appRoot = AppRoot
    [pscustomobject]@{ Execute = (Join-Path $appRoot 'tsar_launch.exe'); WorkingDirectory = $appRoot
                       Arguments = 'run-room "' + $Id + '" "' + (RoomLog) + '"' }
}
function LegacyTaskAction {
    $appRoot = AppRoot
    [pscustomobject]@{ Execute = (Join-Path $env:SystemRoot 'System32\wscript.exe'); WorkingDirectory = $appRoot
                       Arguments = '"' + (Join-Path $appRoot 'run_room.vbs') + '" "' + $Id + '" "' + (RoomLog) + '"' }
}
# The form of one task's single action by its Execute: exe | wscript | other | missing (install's rollback gate reads it).
function ExecuteForm($task) {
    if (-not $task) { return 'missing' }
    $rows = @($task.Actions)
    if ($rows.Count -ne 1) { return 'other' }
    if ($rows[0].Execute -match '(?i)(^|\\)tsar_launch\.exe$') { return 'exe' }
    if ($rows[0].Execute -match '(?i)(^|\\)wscript\.exe$') { return 'wscript' }
    return 'other'
}
# One receipt line in the room's home when a legacy task action is rewritten: the old Execute and Arguments, so the change is on record.
function WriteMigrationReceipt([string]$label, $old) {
    New-Item -ItemType Directory -Path $RoomHome -Force | Out-Null
    $stamp = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss', [cultureinfo]::InvariantCulture)
    Add-Content -LiteralPath (Join-Path $RoomHome 'task_migration.log') -Encoding ascii `
        -Value "$stamp $label wscript -> tsar_launch.exe; was Execute=$($old.Execute) Arguments=$($old.Arguments)"
}
# Re-point one existing task's action from the exact legacy form to the exe form, read it back, and leave a receipt. Set-ScheduledTask
# replaces the action only: triggers, principal and settings stay.
function MigrateAction([string]$label, $task, $new) {
    $old = @($task.Actions)[0]
    $act = New-ScheduledTaskAction -Execute $new.Execute -Argument $new.Arguments -WorkingDirectory $new.WorkingDirectory
    Set-ScheduledTask -TaskName $label -Action $act | Out-Null
    $now = Get-ScheduledTask -TaskName $label
    if (-not (ActionMatches $now.Actions $new)) { throw "task $label does not read back in the exe form after the migration" }
    WriteMigrationReceipt $label $old
}
function ActionMatches($actions, $expected) {
    $rows = @($actions)
    $rows.Count -eq 1 -and $rows[0].Execute -ceq $expected.Execute -and $rows[0].Arguments -ceq $expected.Arguments -and
        $rows[0].WorkingDirectory -ceq $expected.WorkingDirectory
}
# The one exact restart-helper action: the installed runtime's restart_room.vbs. Preflight and EnsureRestartTask both use it, so
# neither passes what the other refuses.
function ExpectedHelper {
    $appRoot = AppRoot
    [pscustomobject]@{ Execute = (Join-Path $appRoot 'tsar_launch.exe'); WorkingDirectory = $appRoot
        Arguments = 'restart-room "' + $Id + '" "' + (Join-Path $RoomHome 'restart.json') + '" "' + (Join-Path $RoomHome 'restart.log') + '"' }
}
function LegacyHelper {
    $appRoot = AppRoot
    [pscustomobject]@{ Execute = (Join-Path $env:SystemRoot 'System32\wscript.exe'); WorkingDirectory = $appRoot
        Arguments = '"' + (Join-Path $appRoot 'restart_room.vbs') + '" "' + $Id + '" "' + (Join-Path $RoomHome 'restart.json') + '" "' + (Join-Path $RoomHome 'restart.log') + '"' }
}
# The installed launcher a new room's tasks name. Checked before any Scheduler write, so a missing one leaves nothing registered.
function AssertLaunchers {
    $path = Join-Path (AppRoot) 'tsar_launch.exe'
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "no installed runtime launcher at $path; run python -m room.install" }
}
function AssertHelperCompatible($helper) {
    if (-not ((ActionMatches $helper.Actions (ExpectedHelper)) -or (ActionMatches $helper.Actions (LegacyHelper)))) {
        throw "restart helper $restartTaskName has a mismatched action (not this room's expected form; it needs an explicit migration); refusing to replace it"
    }
}
function ActivationPreflight {
    $task = Task
    if (-not $task) { throw "activation ${Id}: task $taskName is missing; no task created" }
    if (-not ((ActionMatches $task.Actions (InstalledTaskAction)) -or (ActionMatches $task.Actions (LegacyTaskAction)))) {
        throw "activation ${Id}: task $taskName must have exactly one installed action; checkout or mismatched actions refused"
    }
    $helper = Get-ScheduledTask -TaskName $restartTaskName -ErrorAction SilentlyContinue
    if ($helper) {
        try { AssertHelperCompatible $helper } catch { throw "activation ${Id}: $($_.Exception.Message); no install" }
        if ([string]$helper.State -eq 'Running') { throw "restart helper for room $Id is already running" }
    }
}
function EnsureTask {
    $task = Task
    if ($Id -ceq 'tsar' -and $task) {
        # An existing tsar task is never replaced and is otherwise left as it is (it may be the checkout form); only the exact legacy
        # installed form migrates. With NO task (the bundled room on a fresh box, P49-32) tsar registers like any room below.
        if ($ProjectDir -and [string]$task.State -ne 'Running' -and (ActionMatches $task.Actions (LegacyTaskAction))) {
            AssertLaunchers
            MigrateAction $taskName $task (InstalledTaskAction)
        }
        return
    }
    New-Item -ItemType Directory -Path $RoomHome -Force | Out-Null
    # The installed runtime's launcher sits beside current.txt (room.install publishes it). An existing task is accepted only when
    # its action is exactly the exe form, or the exact legacy form, which is migrated to the exe (action only, read back, receipt in
    # the room's home); anything else is refused, never replaced. A new task is registered with the exe form.
    $expected = InstalledTaskAction
    if ($task) {
        if (ActionMatches $task.Actions $expected) { return }
        if (-not (ActionMatches $task.Actions (LegacyTaskAction))) { throw "task $taskName exists with a different action; refusing to replace it" }
        AssertLaunchers
        MigrateAction $taskName $task $expected
        return
    }
    AssertLaunchers
    $taskAction = New-ScheduledTaskAction -Execute $expected.Execute -Argument $expected.Arguments -WorkingDirectory $expected.WorkingDirectory
    $who = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $principal = New-ScheduledTaskPrincipal -UserId $who -LogonType Interactive -RunLevel Limited
    $logon = New-ScheduledTaskTrigger -AtLogOn -User $who
    $tick = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) `
        -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 365)
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
        -RestartInterval (New-TimeSpan -Minutes 1) -RestartCount 999 -Priority 4
    Register-ScheduledTask -TaskName $taskName -Action $taskAction -Principal $principal `
        -Trigger @($logon, $tick) -Settings $settings | Out-Null
}
# MultipleInstances=IgnoreNew: a start while the killed instance's wscript still winds down is ignored and the room
# stays dark (Project Canon §0.5; 9-23 about 3 min). Wait for the task to leave Running before returning or starting.
function WaitTaskIdle {
    for ($i = 0; $i -lt 40 -and (Task).State -eq 'Running'; $i++) { Start-Sleep -Milliseconds 250 }
    if ((Task).State -eq 'Running') { throw "task $taskName is still Running after room $Id stopped" }
}
function StopSelected {
    Report "initial room state probe started"
    $before = RoomState
    $script:oldBootId = $before.boot_id
    if ($before.occupied) { Report "probe $script:probeSource room_id=$Id pid=$($before.pid)" }
    else { Report "no listener on port $Port" }
    if ($before.occupied -and -not $before.up) { throw $before.error }
    EnsureTask
    if ($before.up) {
        $daemon = Get-CimInstance Win32_Process -Filter "ProcessId=$($before.pid)"
        $matching = @(MatchingDaemons | Where-Object ProcessId -eq $before.pid)
        if (-not $daemon -or $matching.Count -ne 1) {
            throw "port $Port listener pid $($before.pid) is not the registered room $Id daemon"
        }
        $wrapper = Get-CimInstance Win32_Process -Filter "ProcessId=$($daemon.ParentProcessId)"
        if ($wrapper -and $wrapper.Name -ne 'cmd.exe') { $wrapper = $null }
    }
    Disable-ScheduledTask -TaskName $taskName | Out-Null
    if ((Task).Settings.Enabled) { throw "task $taskName did not confirm disabled; listener left running" }
    if ($before.up) {
        $currentPids = @(Listener)
        if ($currentPids.Count -ne 1 -or $currentPids[0] -ne $before.pid) {
            Enable-ScheduledTask -TaskName $taskName | Out-Null
            throw "port $Port listener changed before room $Id could be stopped"
        }
        Report "kill pid $($before.pid) started"
        Stop-Process -Id $before.pid -Force
        Report "killed pid $($before.pid)"
        if ($wrapper) { Stop-Process -Id $wrapper.ProcessId -Force -ErrorAction SilentlyContinue }
    }
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    for ($i = 0; $i -lt 40 -and @(Listener).Count -gt 0; $i++) { Start-Sleep -Milliseconds 250 }
    if (@(Listener).Count -gt 0) { throw "port $Port did not become free after stopping room $Id" }
    Report "port $Port free"
    AssertCount 0
    Report "zero room daemons confirmed; waiting for task idle"
    WaitTaskIdle
    Report "task idle"
}
function StartSelected {
    EnsureTask
    $before = RoomState
    if ($before.occupied) {
        if ($before.up) { AssertRunning $before; return }
        throw $before.error
    }
    Enable-ScheduledTask -TaskName $taskName | Out-Null
    Report "task enabled; waiting for idle before start"
    WaitTaskIdle
    Report "task idle before start"
    Start-ScheduledTask -TaskName $taskName
    Report "task $taskName started"
    # Time-based, not a poll count: one RoomState can take 20 s, and tsar binds 108-262 s after launch. room_tasks.py INNER_WAIT_S
    # mirrors this literal; its outer timeouts sit past it.
    $startWaitS = 300
    $waitClock = [Diagnostics.Stopwatch]::StartNew()
    for ($i = 0; $waitClock.Elapsed.TotalSeconds -lt $startWaitS; $i++) {
        Report "poll $i room state probe started"
        $current = RoomState
        Report "poll $i room state probe finished: up=$($current.up) occupied=$($current.occupied)"
        if ($current.up) {
            Report "identity answered via $script:probeSource boot=$script:probeBootId pid=$($current.pid)"
            AssertRunning $current
            Report "one room daemon confirmed"
            return
        }
        if ($current.occupied) { throw $current.error }
        Start-Sleep -Milliseconds 250
    }
    throw "room $Id did not answer on port $Port within $startWaitS seconds"
}
# Ask the Scheduler to start the room's task and return at once, never waiting for the bind (that is StartSelected's 300 s, too long for a
# request). Answers what it found, not what it proved: 'already running' (this room answers on its port), 'in progress' (the task is Running
# and nothing listens yet, the normal 108-262 s startup, so no second Start and no failure), or 'launch requested' (Start-ScheduledTask
# accepted; the daemon is not proved up, the caller's own readback does that). A port held by anything else throws, as StartSelected does.
function LaunchSelected {
    EnsureTask
    $before = RoomState
    if ($before.occupied) {
        if ($before.up) { AssertRunning $before; return 'already running' }
        throw $before.error
    }
    if ($before.task_state -ceq 'Running') { return 'in progress' }
    Enable-ScheduledTask -TaskName $taskName | Out-Null
    Start-ScheduledTask -TaskName $taskName
    return 'launch requested'
}
# The restart helper: a Scheduler task outside the daemon's Job Object, so a room can restart itself (Project Canon
# §0.5). No triggers; launch_restart starts it. It refuses a task whose action differs, as EnsureTask does.
function EnsureRestartTask {
    $helper = Get-ScheduledTask -TaskName $restartTaskName -ErrorAction SilentlyContinue
    if ($helper) {
        AssertHelperCompatible $helper
        # a legacy helper that is not Running moves to the exe now; a Running one finishes as it is and moves at its next ensure
        if (-not (ActionMatches $helper.Actions (ExpectedHelper)) -and [string]$helper.State -ne 'Running') {
            AssertLaunchers
            MigrateAction $restartTaskName $helper (ExpectedHelper)
        }
        return
    }
    AssertLaunchers
    $expected = ExpectedHelper
    $helperAction = New-ScheduledTaskAction -Execute $expected.Execute -Argument $expected.Arguments `
        -WorkingDirectory $expected.WorkingDirectory
    $who = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $principal = New-ScheduledTaskPrincipal -UserId $who -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 15)
    Register-ScheduledTask -TaskName $restartTaskName -Action $helperAction -Principal $principal `
        -Settings $settings | Out-Null
}
# P36-17: re-point a room's run task and restart helper from the home they name now (-FromHome) to -RoomHome. Both are judged against
# their exact expected form first, for the old home or the new one (a task already on the new form is left alone, so a rerun is safe);
# anything else, a task Running, or a missing run task throws before either is written. A home-independent form (tsar's run task logs
# to its project) matches both and is never touched. Triggers, principal and settings stay: only the action is replaced.
function MigrateTasks {
    if (-not $FromHome) { throw 'migrate_tasks needs -FromHome' }
    $newHome = $script:RoomHome
    $script:RoomHome = $FromHome
    $oldRun = InstalledTaskAction; $oldHelper = ExpectedHelper; $oldRunLegacy = LegacyTaskAction; $oldHelperLegacy = LegacyHelper
    $script:RoomHome = $newHome
    $newRun = InstalledTaskAction; $newHelper = ExpectedHelper; $newRunLegacy = LegacyTaskAction; $newHelperLegacy = LegacyHelper
    $task = Task
    if (-not $task) { throw "task $taskName is missing; nothing to migrate" }
    $helper = Get-ScheduledTask -TaskName $restartTaskName -ErrorAction SilentlyContinue
    if ([string]$task.State -eq 'Running' -or ($helper -and [string]$helper.State -eq 'Running')) { throw "room $Id has a task Running; not migrated" }
    # P49-24: a task in any exact known form (exe or legacy wscript, old home or new) converges to the exe form at the new home; only
    # the new home's exe form is "already new".
    $plan = @(@{ name = 'run'; task = $task; old = $oldRun; new = $newRun; label = $taskName; others = @($oldRunLegacy, $newRunLegacy) })
    if ($helper) { $plan += @{ name = 'helper'; task = $helper; old = $oldHelper; new = $newHelper; label = $restartTaskName; others = @($oldHelperLegacy, $newHelperLegacy) } }
    $verdict = [ordered]@{ id = $Id }
    foreach ($p in $plan) {
        if (ActionMatches $p.task.Actions $p.new) { $p.state = 'new' }
        elseif ((ActionMatches $p.task.Actions $p.old) -or (ActionMatches $p.task.Actions $p.others[0]) -or (ActionMatches $p.task.Actions $p.others[1])) { $p.state = 'old' }
        else { throw "task $($p.label) is not in the exact expected form for either home; not migrated" }
    }
    foreach ($p in $plan) {
        if ($p.state -eq 'old') {
            $act = New-ScheduledTaskAction -Execute $p.new.Execute -Argument $p.new.Arguments -WorkingDirectory $p.new.WorkingDirectory
            Set-ScheduledTask -TaskName $p.label -Action $act | Out-Null
        }
        $now = Get-ScheduledTask -TaskName $p.label
        if (-not (ActionMatches $now.Actions $p.new)) { throw "task $($p.label) does not read back in the new form" }
        $verdict[$p.name] = $(if ($p.state -eq 'old') { 'migrated' } else { 'already new' })
    }
    if (-not $helper) { $verdict['helper'] = 'absent' }
    $verdict
}
# P36-35: remove an unregistered room's own run task and restart helper (-Id, -Port and -RoomHome are the removed registry row's, so
# the expected forms are the ones EnsureTask and EnsureRestartTask made). Both tasks are judged BEFORE either is touched: one that is
# Running throws and nothing is removed. A task whose action is not the exact installed form is KEPT and named, never removed; a
# missing one reads "absent". Each removal is read back. The verdict names every outcome: removed, absent, kept, or NOT removed.
# "Absent" is only the Scheduler's own no-such-task answer: any other failed read throws by name (f-r F2, qc_a 1003284).
function ReadTask($label) {
    try { Get-ScheduledTask -TaskName $label -ErrorAction Stop }
    catch {
        if ($_.CategoryInfo.Category -eq 'ObjectNotFound') { return $null }
        throw "cannot read task ${label}: $($_.Exception.Message)"
    }
}
function RemoveTasks {
    if ($Id -ceq 'tsar') { throw 'the tsar tasks are never removed' }
    $plan = @(@{ name = 'run'; label = $taskName; expected = (InstalledTaskAction); legacy = (LegacyTaskAction) },
              @{ name = 'helper'; label = $restartTaskName; expected = (ExpectedHelper); legacy = (LegacyHelper) })
    foreach ($p in $plan) {
        $p.task = ReadTask $p.label
        if ($p.task -and [string]$p.task.State -eq 'Running') { throw "task $($p.label) is Running; nothing removed" }
    }
    $verdict = [ordered]@{ id = $Id }
    foreach ($p in $plan) {
        if (-not $p.task) { $verdict[$p.name] = 'absent'; continue }
        if (-not (ActionMatches $p.task.Actions $p.expected) -and -not (ActionMatches $p.task.Actions $p.legacy)) { $verdict[$p.name] = "kept: $($p.label) is not the exact installed form"; continue }
        try {
            Unregister-ScheduledTask -TaskName $p.label -Confirm:$false
            if (ReadTask $p.label) { throw 'it still reads back after the removal' }
            $verdict[$p.name] = 'removed'
        } catch { $verdict[$p.name] = "NOT removed: $($_.Exception.Message)" }
    }
    $verdict
}
function LaunchRestart {
    New-Item -ItemType Directory -Path $RoomHome -Force | Out-Null
    EnsureRestartTask
    if ([string](Get-ScheduledTask -TaskName $restartTaskName).State -eq 'Running') {
        throw "restart helper for room $Id is already running"
    }
    Start-ScheduledTask -TaskName $restartTaskName
    for ($i = 0; $i -lt 20 -and [string](Get-ScheduledTask -TaskName $restartTaskName).State -ne 'Running'; $i++) {
        Start-Sleep -Milliseconds 250
    }
    if ([string](Get-ScheduledTask -TaskName $restartTaskName).State -ne 'Running') {
        throw "the Scheduler did not start $restartTaskName"
    }
}

# P25 stopped-room proof: ONE complete process read and ONE complete listener read for every row, each with a positive control,
# so "none found" can never be a failed read. A lifecycle row matches an action word and this room's id as arguments (a path that
# merely contains the id never matches), and never this script's own process.
function LifecyclePattern([string]$roomId) {
    $id = [regex]::Escape($roomId)
    return "room_tasks(\.ps1)?['`"]?\s+(-Action\s+)?(restart|start|stop|ensure)\s+(-Id\s+)?$id(\s|$)|-Action\s+(restart|start|stop|ensure)\s.*-Id\s+$id(\s|$)|restart_room\.ps1['`"]?\s+$id(\s|$)"
}
# P46-21: what a census row IS, from the room's own launch arguments (spawn.py build_argv, vendor_argv): a shim is python running shim.py as its
# script (the first argument) with --dir under this room's chairs folder; a Claude pane has --settings and --mcp-config under it. Any other
# line that merely names the chairs folder is `other`: named, never ended, and the stopped proof refuses on it.
function SeatShape([string]$name, [string]$line, [string]$needle) {
    $under = { param($flag) $line -match ('(?i)\s--' + $flag + '\s+"?' + [regex]::Escape($needle)) }
    if ($name -in 'python.exe', 'pythonw.exe' -and $line -match '(?i)^(?:"[^"]+"|\S+)\s+(?:"[^"]*[\\/]shim\.py"|\S*[\\/]shim\.py)(?:\s|$)' -and (& $under 'dir')) { return 'shim' }
    if ($name -eq 'claude.exe' -and (& $under 'settings') -and (& $under 'mcp-config')) { return 'claude' }
    return 'other'
}
function ProofBatch($rows) {
    $procs = @(Get-CimInstance Win32_Process -ErrorAction Stop)
    $listen = @(Get-NetTCPConnection -State Listen -ErrorAction Stop)
    # A line unreadable in the one snapshot is checked ONCE more against its own pid and creation time (no wait, no loop): a process
    # that exited or whose pid is reused is gone (positive evidence only); the same process now readable replaces its row, so every
    # projection below reads its line; anything else (still null, a failed read, no creation time to compare) stays a named blocker.
    # This never says a global null is unrelated to a room, and a process that starts after the final snapshot is not guaranteed caught.
    # A still-null row whose SessionId reads exactly 0 on BOTH reads goes to null_session0 instead: room_stop sets it aside only for a room
    # whose run task is Interactive (task_logon below), whose seats then cannot be in session 0, and never when it owns THIS room's listener.
    $nullLines = @(); $nullSession0 = @(); $nullGone = 0; $nullResolved = 0; $fresh = @{}
    foreach ($p in @($procs | Where-Object { $_.Name -match '^(python|pythonw|wt|claude|node|codex)\.exe$' -and $null -eq $_.CommandLine })) {
        $made = $(if ($p.CreationDate) { $p.CreationDate.ToFileTimeUtc() } else { $null })
        $again = $null; $read = $true
        try { $again = @(Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ProcessId)" -ErrorAction Stop) } catch { $read = $false }
        $made2 = $(if ($read -and $again.Count -gt 0 -and $again[0].CreationDate) { $again[0].CreationDate.ToFileTimeUtc() } else { $null })
        if ($read -and $again.Count -eq 0) { $nullGone++; continue }
        if ($made -and $made2 -and $made -ne $made2) { $nullGone++; continue }
        if ($made -and $made2 -and $null -ne $again[0].CommandLine) { $fresh[[int]$p.ProcessId] = $again[0]; $nullResolved++; continue }
        $unread = [ordered]@{ name = [string]$p.Name; pid = [int]$p.ProcessId; created = $made }
        if ($made -and $made2 -and [string]$p.SessionId -ceq '0' -and [string]$again[0].SessionId -ceq '0') { $nullSession0 += $unread }
        else { $nullLines += $unread }
    }
    if ($fresh.Count) { $procs = @($procs | ForEach-Object { if ($fresh.ContainsKey([int]$_.ProcessId)) { $fresh[[int]$_.ProcessId] } else { $_ } }) }
    $rooms = [ordered]@{}
    foreach ($row in $rows) {
        Select-Room ([string]$row.id) ([int]$row.port) ([string]$row.room_home)
        $task = Task
        $helper = Get-ScheduledTask -TaskName $restartTaskName -ErrorAction SilentlyContinue
        $daemonPattern = DaemonPattern $Id
        $lifecyclePattern = LifecyclePattern $Id
        $needle = ($RoomHome.Replace('/', '\').TrimEnd('\') + '\chairs\')
        $daemons = 0; $lifecycle = @(); $census = @()
        foreach ($p in $procs) {
            $line = $p.CommandLine
            if ($null -eq $line) { continue }
            if ($p.Name -in 'python.exe', 'pythonw.exe' -and $line -match $daemonPattern) { $daemons++ }
            if ($p.ProcessId -ne $PID -and $p.Name -in 'python.exe', 'pythonw.exe', 'powershell.exe', 'pwsh.exe', 'wscript.exe' -and
                $line -match $lifecyclePattern) { $lifecycle += [int]$p.ProcessId }
            if ($line.IndexOf($needle, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                # P46-21: the shape is read from this one table and travels with the (pid, created) pair, which a process cannot change
                $census += [ordered]@{ pid = [int]$p.ProcessId; name = [string]$p.Name; created = $p.CreationDate.ToFileTimeUtc()
                                       shape = (SeatShape ([string]$p.Name) $line $needle) }
            }
        }
        $rooms[$Id] = [ordered]@{ task_state = $(if ($task) { [string]$task.State } else { 'Missing' });
            task_logon = $(if ($task -and $task.Principal) { [string]$task.Principal.LogonType } else { $null });
            helper_running = [bool]($helper -and [string]$helper.State -eq 'Running');
            listener = [bool]@($listen | Where-Object { $_.LocalPort -eq $Port }).Count;
            listener_pid = @($listen | Where-Object { $_.LocalPort -eq $Port } | ForEach-Object { [int]$_.OwningProcess } | Sort-Object -Unique);
            daemons = $daemons; lifecycle = @($lifecycle); census = @($census) }
    }
    [ordered]@{ controls = [ordered]@{ pid_seen = [bool]($procs | Where-Object { $_.ProcessId -eq $PID });
                                       port_135 = [bool]@($listen | Where-Object { $_.LocalPort -eq 135 }).Count;
                                       null_lines = @($nullLines); null_session0 = @($nullSession0); null_gone = $nullGone; null_resolved = $nullResolved;
                                       null_kept = @($nullLines).Count };
                rooms = $rooms }
}

try {
    if ($Action -eq 'status_batch') {
        $rows = [Console]::In.ReadToEnd() | ConvertFrom-Json
        $results = foreach ($row in $rows) {
            Select-Room ([string]$row.id) ([int]$row.port) ([string]$row.room_home)
            try { RoomState }
            catch { [ordered]@{ id = $Id; up = $false; error = $_.Exception.Message } }
        }
        ConvertTo-Json -InputObject @($results) -Compress -Depth 4
        exit 0
    }
    if ($Action -eq 'action_forms') {
        # P49-24 rollback gate: every registered room's run task and restart helper, by the form of its one action. Read-only.
        $rows = [Console]::In.ReadToEnd() | ConvertFrom-Json
        $forms = [ordered]@{}
        foreach ($row in @($rows)) {
            Select-Room ([string]$row.id) ([int]$row.port) ([string]$row.room_home)
            $forms[$Id] = [ordered]@{ run = (ExecuteForm (Task)); helper = (ExecuteForm (Get-ScheduledTask -TaskName $restartTaskName -ErrorAction SilentlyContinue)) }
        }
        ConvertTo-Json -InputObject $forms -Compress -Depth 4
        exit 0
    }
    if ($Action -eq 'created_snapshot') {
        # One process-table read with its positive control (this script's own pid), pid -> creation FILETIME: it needs no process
        # handle, so it can date a pid whose handle is refused (room_stop recovers an unreadable report pair from it).
        $procs = @(Get-CimInstance Win32_Process -ErrorAction Stop)
        $rows = [ordered]@{}
        foreach ($p in $procs) { $rows["$($p.ProcessId)"] = $(if ($p.CreationDate) { $p.CreationDate.ToFileTimeUtc() } else { $null }) }
        ConvertTo-Json -InputObject ([ordered]@{ control = [bool]($procs | Where-Object { $_.ProcessId -eq $PID }); rows = $rows }) -Compress -Depth 4
        exit 0
    }
    if ($Action -eq 'proof_batch') {
        $rows = [Console]::In.ReadToEnd() | ConvertFrom-Json
        ConvertTo-Json -InputObject (ProofBatch @($rows)) -Compress -Depth 6
        exit 0
    }
    switch ($Action) {
        'activation_preflight' {
            ActivationPreflight
            ConvertTo-Json -InputObject ([ordered]@{ id = $Id; runtime = 'installed' }) -Compress
            exit 0
        }
        'migrate_tasks' {
            ConvertTo-Json -InputObject (MigrateTasks) -Compress
            exit 0
        }
        'remove_tasks' {
            ConvertTo-Json -InputObject (RemoveTasks) -Compress
            exit 0
        }
        'ensure' { EnsureTask }
        'start' { StartSelected }
        'launch' {
            ConvertTo-Json -InputObject ([ordered]@{ id = $Id; launch = (LaunchSelected) }) -Compress
            exit 0
        }
        'stop' { StopSelected }
        'restart' { StopSelected; StartSelected }
        'helper_state' {
            $helper = Get-ScheduledTask -TaskName $restartTaskName -ErrorAction SilentlyContinue
            ConvertTo-Json -InputObject ([ordered]@{ id = $Id; running = [bool]($helper -and [string]$helper.State -eq 'Running') }) -Compress
            exit 0
        }
        'launch_restart' {
            LaunchRestart
            ConvertTo-Json -InputObject ([ordered]@{ id = $Id; launched = $true }) -Compress
            exit 0
        }
    }
    Report "final room status probe started"
    $final = RoomState
    Report "final room status probe finished: up=$($final.up) boot=$script:probeBootId"
    if ($Action -eq 'restart') {
        if (-not $final.up -or [string]::IsNullOrEmpty($final.boot_id)) {
            throw "room $Id restarted but reports no boot_id"
        }
        if ($script:oldBootId -and $final.boot_id -ceq $script:oldBootId) {
            throw "room $Id still reports its old boot $($final.boot_id) after the restart"
        }
        $final['old_boot_id'] = $script:oldBootId
    }
    $final | ConvertTo-Json -Compress -Depth 4
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
