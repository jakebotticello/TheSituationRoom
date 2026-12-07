param([Parameter(Mandatory)][string]$RoomId)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
# P49-18: the interpreter is the one room.install recorded in %LOCALAPPDATA%\TSaR\app\python.txt. No fallback.
$pythonFile = Join-Path $env:LOCALAPPDATA 'TSaR\app\python.txt'
if (-not (Test-Path -LiteralPath $pythonFile -PathType Leaf)) { throw "restart_room: $pythonFile is missing; run room.install first" }
$python = (Get-Content -LiteralPath $pythonFile -TotalCount 1)
if (-not $python -or $python -notmatch '^[A-Za-z]:\\[^"]+$' -or -not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "restart_room: $pythonFile does not name an absolute path to an existing file; run room.install again"
}
Push-Location $repo
try {
    & $python -m room.room_tasks restart $RoomId
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
