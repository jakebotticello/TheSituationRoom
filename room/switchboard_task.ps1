param(
    [Parameter(Mandatory)][ValidateSet('status', 'ensure', 'start', 'stop', 'helper_state', 'launch_restart')][string]$Action,
    [int]$Port = 8780,
    # the install root (app\): the task names its STABLE launcher app\run_switchboard.vbs, which follows current.txt (P21-63)
    [string]$AppRoot,
    # only the isolated fresh-install walk names another (plan r3 §2.3); it must still be a TSaRSwitchboard task
    [string]$TaskName = 'TSaRSwitchboard'
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
if (-not $AppRoot) { $AppRoot = Split-Path -Parent $repo }
# P49-24: every task names the one compiled launcher, app\tsar_launch.exe (no WSH, VBScript or PowerShell at launch). The pre-exe form,
# wscript.exe on app\run_switchboard.vbs, is recognised ('legacy') only as the migration source: `ensure` rewrites it to the exe.
$launcher = Join-Path $AppRoot 'tsar_launch.exe'
$script = Join-Path $AppRoot 'run_switchboard.vbs'
if ($TaskName -cnotmatch '^TSaRSwitchboard(_[A-Za-z0-9]+)?$') { throw "Invalid switchboard task name '$TaskName'" }
$taskName = $TaskName
$homeDir = Join-Path $env:LOCALAPPDATA 'TSaR\switchboard'
$logFile = Join-Path $homeDir 'switchboard.log'
# G54: the restart helper is its own task, so a Steward stop (which ends this task's whole process tree) cannot end it
$restartTaskName = $taskName + 'Restart'
$restartScript = Join-Path $AppRoot 'restart_switchboard.vbs'
$wscript = Join-Path $env:SystemRoot 'System32\wscript.exe'
$exeArguments = 'run-switchboard "' + $logFile + '"'
$legacyArguments = '"' + $script + '" "' + $logFile + '"'
$helperExeArguments = 'restart-switchboard "' + (Join-Path $homeDir 'restart.json') + '" "' + (Join-Path $homeDir 'restart.log') + '"'
$helperLegacyArguments = '"' + $restartScript + '" "' + (Join-Path $homeDir 'restart.json') + '" "' + (Join-Path $homeDir 'restart.log') + '"'
# The form of one task's single action: exe | wscript | other, by its Execute (install's rollback gate reads it as task_form/helper_form).
function ExecuteForm($task) {
    if (-not $task) { return 'missing' }
    $rows = @($task.Actions)
    if ($rows.Count -ne 1) { return 'other' }
    if ($rows[0].Execute -match '(?i)(^|\\)tsar_launch\.exe$') { return 'exe' }
    if ($rows[0].Execute -match '(?i)(^|\\)wscript\.exe$') { return 'wscript' }
    return 'other'
}
if ($Port -lt 1024 -or $Port -gt 65535) { throw "Invalid switchboard port $Port" }

function Task { Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue }
function Listener {
    @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique)
}
# The listener is the switchboard only if it answers /api/health as one AND its command line is the switchboard's: the bare
# switchboard or room.host, which composes it with the Steward. `entry` says which; room.switchboard_ctl pairs it with health's
# `components` before it treats the listener as a host.
function ActionShape {
    $task = Task
    if (-not $task) { return 'missing' }
    $taskAction = @($task.Actions)[0]
    # A Windows path compares without case: the install root arrives as the directory's on-disk case (Python's resolve()), the task was
    # registered with the case LOCALAPPDATA gave it. A different path or argument structure is still 'other'.
    if ($taskAction.Execute -ieq $launcher) {
        if ($taskAction.Arguments -ieq $exeArguments) { return 'stable' }
        return 'other'
    }
    if ($taskAction.Execute -notmatch '(?i)(^|\\)wscript\.exe$') { return 'other' }
    if ($taskAction.Arguments -ieq $legacyArguments) { return 'legacy' }
    $old = '^"' + [regex]::Escape($AppRoot) + '\\[0-9a-f]{40}\\room\\switchboard_hidden\.vbs" "' + [regex]::Escape($logFile) + '"$'
    if ($taskAction.Arguments -imatch $old) { return 'old' }
    return 'other'
}
# A health call that ran out of time, as opposed to one that was refused, reset or answered wrongly: Windows PowerShell raises a
# WebException with Status Timeout, PowerShell 7 a TaskCanceledException or a TimeoutException (possibly as an inner exception).
function IsTimeout($exception) {
    for ($e = $exception; $e; $e = $e.InnerException) {
        if (($e -is [System.Net.WebException] -and $e.Status -eq [System.Net.WebExceptionStatus]::Timeout) -or
            $e -is [System.Threading.Tasks.TaskCanceledException] -or $e -is [System.TimeoutException]) { return $true }
    }
    return $false
}
function IsConnectionRefused($exception) {
    for ($e = $exception; $e; $e = $e.InnerException) {
        if ($e -is [System.Net.Sockets.SocketException] -and
            $e.SocketErrorCode -eq [System.Net.Sockets.SocketError]::ConnectionRefused) { return $true }
    }
    return $false
}
# `-Started` is for the one caller that has just started the task: a switchboard binds 8780 before it serves (the fleet issuance
# runs in between, ~14 s measured), so a listener whose command line is the switchboard's and whose health call times out or refuses is
# `pending`, not an error. Every other caller, and every other failure, still reports an error.
function SwitchboardState([switch]$Started) {
    $pids = @(Listener)
    $task = Task
    $result = [ordered]@{ port = $Port; up = $false; occupied = ($pids.Count -gt 0); pending = $false; pid = $null; boot_id = $null;
                          version = $null; entry = $null; task_name = $taskName;
                          task_state = $(if ($task) { [string]$task.State } else { 'Missing' });
                          action_shape = (ActionShape); task_form = (ExecuteForm $task); helper_form = (ExecuteForm (RestartTask));
                          error = $null }
    if ($pids.Count -gt 1) { $result.error = "port $Port has multiple listeners"; return $result }
    if ($pids.Count -eq 1) {
        $result.pid = [int]$pids[0]
        try {
            $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($result.pid)"
            if (-not $proc -or $proc.CommandLine -notmatch '-u\s+-m\s+room\.(switchboard|host)\s*$') {
                throw "port $Port listener pid $($result.pid) is not the switchboard process"
            }
            $entry = $Matches[1]
            try {
                $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 5
            } catch {
                if ($Started -and ((IsTimeout $_.Exception) -or (IsConnectionRefused $_.Exception))) { $result.pending = $true; return $result }
                throw
            }
            if ($health.service -cne 'tsar-switchboard') { throw "port $Port reports service '$($health.service)'" }
            $result.up = $true; $result.boot_id = $health.boot_id; $result.version = $health.version
            $result.entry = $entry
        } catch {
            $result.error = "port $Port is held by something that is not the switchboard: $($_.Exception.Message)"
        }
    }
    return $result
}
function ExeAction($arguments) { New-ScheduledTaskAction -Execute $launcher -Argument $arguments -WorkingDirectory $AppRoot }
function EnsureTask {
    $shape = ActionShape
    if ($shape -eq 'stable') { return }
    if ($shape -eq 'other') { throw "task $taskName exists with a different action; refusing to replace it" }
    if ($shape -eq 'legacy' -or $shape -eq 'old') {   # the migrations: the exact wscript form (P21-63's old versioned one too) becomes the exe
        if ((Task).State -eq 'Running') { throw "task $taskName is still Running; stop the switchboard before re-pointing it" }
        if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw "$launcher is not installed; run room.install" }
        Set-ScheduledTask -TaskName $taskName -Action (ExeAction $exeArguments) | Out-Null
        if ((ActionShape) -ne 'stable') { throw "task $taskName does not read back in the exe form after the migration" }
        return
    }
    New-Item -ItemType Directory -Path $homeDir -Force | Out-Null
    $taskAction = ExeAction $exeArguments
    $who = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $principal = New-ScheduledTaskPrincipal -UserId $who -LogonType Interactive -RunLevel Limited
    $logon = New-ScheduledTaskTrigger -AtLogOn -User $who
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
        -RestartInterval (New-TimeSpan -Minutes 1) -RestartCount 999 -Priority 4
    Register-ScheduledTask -TaskName $taskName -Action $taskAction -Principal $principal -Trigger $logon `
        -Settings $settings | Out-Null
}
# IgnoreNew: a start while the killed instance's wscript still winds down is ignored (Project Canon §0.5). Wait for idle.
function WaitTaskIdle {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while ((Task).State -eq 'Running' -and $clock.Elapsed.TotalSeconds -lt 10) { Start-Sleep -Milliseconds 250 }
    if ((Task).State -eq 'Running') { throw "task $taskName is still Running after the switchboard stopped" }
}
function StartSelected {
    EnsureTask
    $before = SwitchboardState
    if ($before.occupied) {
        if ($before.up) { return }
        throw $before.error
    }
    Enable-ScheduledTask -TaskName $taskName | Out-Null
    WaitTaskIdle
    Start-ScheduledTask -TaskName $taskName
    $startWaitSeconds = 120    # a Steward host answered /api/identity at +70.9 s on a healthy boot (room:1441334); switchboard_ctl.TIMEOUT_S must stay above this
    $clock = [Diagnostics.Stopwatch]::StartNew()
    do {
        $current = SwitchboardState -Started
        if ($current.up) { return }
        if ($current.error) { throw $current.error }
        Start-Sleep -Milliseconds 250
    } while ($clock.Elapsed.TotalSeconds -lt $startWaitSeconds)
    throw "the switchboard did not answer on port $Port within $startWaitSeconds seconds; the host may still be starting"
}
function StopSelected {
    $before = SwitchboardState
    if ($before.occupied -and -not $before.up) { throw $before.error }
    if (-not (Task)) { throw "$taskName is missing" }
    if ($before.up) {
        $daemon = Get-CimInstance Win32_Process -Filter "ProcessId=$($before.pid)"
        $wrapper = Get-CimInstance Win32_Process -Filter "ProcessId=$($daemon.ParentProcessId)"
        if ($wrapper -and $wrapper.Name -ne 'cmd.exe') { $wrapper = $null }
    }
    Disable-ScheduledTask -TaskName $taskName | Out-Null
    if ((Task).Settings.Enabled) { throw "task $taskName did not confirm disabled; the switchboard is left running" }
    if ($before.up) {
        $currentPids = @(Listener)
        if ($currentPids.Count -ne 1 -or $currentPids[0] -ne $before.pid) {
            Enable-ScheduledTask -TaskName $taskName | Out-Null
            throw "port $Port listener changed before the switchboard could be stopped"
        }
        Stop-Process -Id $before.pid -Force
        if ($wrapper) { Stop-Process -Id $wrapper.ProcessId -Force -ErrorAction SilentlyContinue }
    }
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while (@(Listener).Count -gt 0 -and $clock.Elapsed.TotalSeconds -lt 10) { Start-Sleep -Milliseconds 250 }
    if (@(Listener).Count -gt 0) { throw "port $Port did not become free after stopping the switchboard" }
    WaitTaskIdle
}
# The helper: no trigger, started by launch_restart, outside the switchboard task's tree (Project Canon §0.5). Its receipt and log sit
# beside switchboard.log; room.switchboard_restart reads and writes the receipt. A task whose action differs is refused, never replaced.
function RestartTask { Get-ScheduledTask -TaskName $restartTaskName -ErrorAction SilentlyContinue }
function RestartRunning { $helper = RestartTask; [bool]($helper -and [string]$helper.State -eq 'Running') }
function HelperShape($helper) {
    $helperAction = @($helper.Actions)[0]
    if ($helperAction.Execute -ieq $launcher -and $helperAction.Arguments -ieq $helperExeArguments) { return 'stable' }
    if ($helperAction.Execute -ieq $wscript -and $helperAction.Arguments -ieq $helperLegacyArguments) { return 'legacy' }
    return 'other'
}
function EnsureRestartTask {
    $helper = RestartTask
    if ($helper) {
        $shape = HelperShape $helper
        if ($shape -eq 'stable') { return }
        if ($shape -eq 'other') { throw "restart helper $restartTaskName has a different action; refusing to replace it" }
        if ([string]$helper.State -eq 'Running') { return }     # a Running legacy helper is migrated at its next ensure
        if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw "$launcher is not installed; run room.install" }
        Set-ScheduledTask -TaskName $restartTaskName -Action (ExeAction $helperExeArguments) | Out-Null
        if ((HelperShape (RestartTask)) -ne 'stable') { throw "restart helper $restartTaskName does not read back in the exe form after the migration" }
        return
    }
    if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw "$launcher is not installed; run room.install" }
    New-Item -ItemType Directory -Path $homeDir -Force | Out-Null
    $helperAction = ExeAction $helperExeArguments
    $who = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $principal = New-ScheduledTaskPrincipal -UserId $who -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 15)
    Register-ScheduledTask -TaskName $restartTaskName -Action $helperAction -Principal $principal -Settings $settings | Out-Null
}
# `ensure` also moves an existing exact-legacy helper onto the exe (never creates one, never refuses an odd one: launch_restart does).
function MigrateHelper {
    $helper = RestartTask
    if ($helper -and (HelperShape $helper) -eq 'legacy') { EnsureRestartTask }
}
function LaunchRestart {
    EnsureRestartTask
    if (RestartRunning) { throw "restart helper $restartTaskName is already running" }
    Start-ScheduledTask -TaskName $restartTaskName
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while (-not (RestartRunning) -and $clock.Elapsed.TotalSeconds -lt 5) { Start-Sleep -Milliseconds 250 }
    if (-not (RestartRunning)) { throw "the Scheduler did not start $restartTaskName" }
}

try {
    if ($Action -eq 'helper_state') {
        [ordered]@{ running = (RestartRunning) } | ConvertTo-Json -Compress
        exit 0
    }
    # The task's `cmd ... >> switchboard.log` fails, with no log, when this folder is missing; a migrated task skips the registering branches
    # that make it (walk-002 S9). status and stop stay read-only.
    if ($Action -in 'ensure', 'start', 'launch_restart') { New-Item -ItemType Directory -Path $homeDir -Force | Out-Null }
    switch ($Action) {
        'ensure' { EnsureTask; MigrateHelper }
        'start' { StartSelected }
        'stop' { StopSelected }
        'launch_restart' { LaunchRestart }
    }
    SwitchboardState | ConvertTo-Json -Compress -Depth 4
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
