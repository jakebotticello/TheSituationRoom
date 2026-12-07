"""Fail-closed guard for PowerShell suites that mock the Task Scheduler (oc#341, OC room:413905).

A test that injects mocks into room_tasks.ps1 must never reach the real Scheduler. GUARD goes first in every injected script: it
aborts (exit 99) before any test body when the real ScheduledTasks module is already loaded, and it stubs EVERY ScheduledTasks
cmdlet the code calls with a throw, so a test's own mock (defined after it, in the script scope) replaces a stub and anything a
test forgot to mock fails loudly instead of touching a real task. GUARD_END re-checks, before a harness's result, that the real
module was never loaded (exit 98)."""

GUARD = r'''
if (Get-Module -Name ScheduledTasks) { [Console]::Error.WriteLine('GUARD: the real ScheduledTasks module is loaded; aborting before any test body'); exit 99 }
foreach ($verb in 'Register', 'Set', 'Get', 'Unregister', 'Start', 'Stop', 'Enable', 'Disable') {
    Set-Item -Path "function:global:$verb-ScheduledTask" -Value ([scriptblock]::Create("throw 'GUARD: a real $verb-ScheduledTask was reached'"))
}
foreach ($noun in 'Action', 'Principal', 'SettingsSet', 'Trigger') {
    Set-Item -Path "function:global:New-ScheduledTask$noun" -Value ([scriptblock]::Create("throw 'GUARD: a real New-ScheduledTask$noun was reached'"))
}
'''

GUARD_END = r'''
if (Get-Module -Name ScheduledTasks) { [Console]::Error.WriteLine('GUARD: the real ScheduledTasks module was loaded during the test'); exit 98 }
'''
