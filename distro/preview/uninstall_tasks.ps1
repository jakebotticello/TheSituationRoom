# Run by TSaR Setup's uninstall (distro/preview/installer.iss, InitializeUninstall), never by hand: stop and delete the scheduled tasks this
# install's room registered, and end what runs from this install, so the program folder can be removed. Exit 0 only when every owned task is
# gone, nothing owned is left running or listening, and no kept task still depends on this install; otherwise exit 1 and the uninstall stops
# BEFORE removing a file (orch 1375460, revw3 1375440/1375473).
#
# A task is TSaR's only when ALL hold: its name is one of the room's own forms, its ONE action is the full installed action that name has
# (Execute, Arguments and WorkingDirectory, as room/switchboard_task.ps1 and room/room_tasks.ps1 build them), and its principal is the current
# user. The room registers its tasks after Setup ends (the TSaR room's task appears when its chair first starts), so ownership is rebuilt here
# from those exact forms rather than read from an install-time list. A task whose name fits but whose action is anything else is KEPT and
# named; if it still runs this install's launcher or a file under this install, it is a failure: the uninstall must not leave a live broken task.
param(
    [Parameter(Mandatory)][string]$Launcher,      # %LOCALAPPDATA%\TSaR\app\tsar_launch.exe
    [Parameter(Mandatory)][string]$Program,       # %LOCALAPPDATA%\Programs\TSaR
    [Parameter(Mandatory)][string]$Venv,          # <product>\frame\.venv
    [Parameter(Mandatory)][string]$Product        # the clone Setup installed from (the product root)
)
$ErrorActionPreference = 'Stop'
foreach ($path in $Launcher, $Program, $Venv, $Product) {
    if ($path -notmatch '^[A-Za-z]:\\[^"%<>{}|*?]+$') { throw "not an absolute path: $path" }
}
$appRoot = Split-Path -Parent $Launcher
$data = Split-Path -Parent $appRoot
$dataPat = [regex]::Escape($data)
$names = '^TSaR(Switchboard(Restart)?|Room(Restart|(_[a-z][a-z0-9_]{0,63})(_Restart)?)?)$'
$underProgram = [WildcardPattern]::Escape($Program) + '\*'      # a folder name with [ ] is a path here, not a wildcard
$underVenv = [WildcardPattern]::Escape($Venv) + '\*'
$dependsOnProgram = '*' + [WildcardPattern]::Escape($Program) + '*'
$dependsOnApp = '*' + [WildcardPattern]::Escape($appRoot) + '*'
$failed = $false

# the exact Arguments each task name has; $null = this name is not one of the forms
function ExpectedArguments([string]$name) {
    $sb = "$data\switchboard"
    if ($name -ceq 'TSaRSwitchboard') { return '^' + [regex]::Escape("run-switchboard `"$sb\switchboard.log`"") + '$' }
    if ($name -ceq 'TSaRSwitchboardRestart') { return '^' + [regex]::Escape("restart-switchboard `"$sb\restart.json`" `"$sb\restart.log`"") + '$' }
    if ($name -ceq 'TSaRRoom') { return '^' + [regex]::Escape("run-room `"tsar`" `"$Product\_scratch\room.log`"") + '$' }
    if ($name -ceq 'TSaRRoomRestart') { return "^restart-room `"tsar`" `"(?<h>$dataPat\\[^`"]+)\\restart\.json`" `"\k<h>\\restart\.log`"$" }
    if ($name -cmatch '^TSaRRoom_(?<id>[a-z][a-z0-9_]{0,63}?)(?<helper>_Restart)?$') {
        $id = $Matches['id']
        if ($Matches['helper']) { return "^restart-room `"$id`" `"(?<h>$dataPat\\[^`"]+)\\restart\.json`" `"\k<h>\\restart\.log`"$" }
        return "^run-room `"$id`" `"$dataPat\\[^`"]+\\room\.log`"$"
    }
    return $null
}

function OwnedProcesses {
    # executable path, never the command line; the uninstaller itself (unins*.exe, in -Program) is never touched
    @(Get-CimInstance Win32_Process | Where-Object {
        $exe = $_.ExecutablePath
        $exe -and ($exe -ieq $Launcher -or $exe -ilike $underProgram -or $exe -ilike $underVenv) -and $_.Name -notlike 'unins*.exe'
    })
}

$me = [System.Security.Principal.WindowsIdentity]::GetCurrent()
# Task Scheduler reads a principal back as the short account name, not MACHINE\name, so the two are compared as SIDs; one that does not
# resolve is not the current user
function IsMe([string]$account) {
    try { ([System.Security.Principal.NTAccount]$account).Translate([System.Security.Principal.SecurityIdentifier]).Value -eq $me.User.Value }
    catch { $false }
}
$owned = @()
foreach ($task in @(Get-ScheduledTask | Where-Object { $_.TaskName -cmatch $names })) {
    $actions = @($task.Actions)
    # does ANY action depend on what is being removed: this install's program folder or the room's app folder (the launcher, and a legacy
    # wscript action's run_room.vbs, which runs the private Python), as its program, its arguments or its working folder
    $uses = $false
    foreach ($action in $actions) {
        foreach ($field in "$($action.Execute)", "$($action.Arguments)", "$($action.WorkingDirectory)") {
            if ($field -ilike $dependsOnProgram -or $field -ilike $dependsOnApp) { $uses = $true }
        }
    }
    $why = $null
    if ($actions.Count -ne 1) { $why = 'it does not have exactly one action' }
    elseif ($actions[0].Execute -ine $Launcher) { $why = "it does not run $Launcher" }
    elseif ($actions[0].WorkingDirectory -ine $appRoot) { $why = "its working folder is not $appRoot" }
    elseif ($actions[0].Arguments -cnotmatch (ExpectedArguments $task.TaskName)) { $why = 'its arguments are not the installed form' }
    elseif (-not (IsMe $task.Principal.UserId)) { $why = "it belongs to $($task.Principal.UserId), not $($me.Name)" }
    if (-not $why) { $owned += $task; continue }
    if ($uses) { Write-Output "REFUSED: $($task.TaskName) still uses this install but $why"; $failed = $true }
    else { Write-Output "kept: $($task.TaskName): $why" }
}
# disable first so a restart policy cannot bring a stopped task back, then stop it
foreach ($task in $owned) {
    Disable-ScheduledTask -TaskName $task.TaskName | Out-Null
    Stop-ScheduledTask -TaskName $task.TaskName -ErrorAction SilentlyContinue
}
# Stop-ScheduledTask alone orphans the worker (Project Canon 0.5): end what runs from this install, then prove none is left running or listening
$pids = @(OwnedProcesses | ForEach-Object { $_.ProcessId })
foreach ($id in $pids) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
$clock = [Diagnostics.Stopwatch]::StartNew()
while (@(OwnedProcesses).Count -gt 0 -and $clock.Elapsed.TotalSeconds -lt 15) { Start-Sleep -Milliseconds 250 }
foreach ($proc in OwnedProcesses) { Write-Output "NOT stopped: pid $($proc.ProcessId) $($proc.ExecutablePath)"; $failed = $true }
try { $listening = @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object { $pids -contains $_.OwningProcess }) }
catch { Write-Output "NOT proven: the listener read failed: $($_.Exception.Message)"; $listening = @(); $failed = $true }
foreach ($conn in $listening) { Write-Output "NOT stopped: pid $($conn.OwningProcess) still listens on $($conn.LocalPort)"; $failed = $true }
if (-not $failed) { Write-Output "stopped: $($pids.Count) process(es), no listener left" }
if ($failed) { exit 1 }                           # nothing is unregistered while a stop or a kept dependency is unresolved
foreach ($task in $owned) {
    try {
        Unregister-ScheduledTask -TaskName $task.TaskName -Confirm:$false
        if (Get-ScheduledTask -TaskName $task.TaskName -ErrorAction SilentlyContinue) { throw 'it still reads back after the removal' }
        Write-Output "removed: $($task.TaskName)"
    } catch {
        Write-Output "NOT removed: $($task.TaskName): $($_.Exception.Message)"
        $failed = $true
    }
}
if ($owned.Count -eq 0) { Write-Output 'no TSaR task ran this install' }
exit ([int]$failed)
