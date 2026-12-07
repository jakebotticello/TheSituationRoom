' The installed runtime's Steward launcher: `python -u -m room.host` (the switchboard and the Steward room in one process, P23-2)
' from the SELECTED installed version, or `-m room.switchboard` from a version that predates room\host.py; no visible window.
' room.install publishes this file to <install root>\run_switchboard.vbs, beside current.txt, so the TSaRSwitchboard task names one
' stable path and each launch follows the pointer (as run_room.vbs does for a room). A running switchboard keeps the version it started
' from; room.install stops and starts it to move it (room/switchboard_ctl.py). Run(..., 0, True) is hidden and waits, so the task stays
' Running while the switchboard runs and MultipleInstances=IgnoreNew refuses the next tick. Argument: the log file path.
' It never falls back to a checkout: a missing or invalid pointer or version is exit 3, a missing or invalid python.txt (the interpreter
' room.install recorded) exit 4, a refused argument exit 2.
Option Explicit

Dim shell
Dim fso
Dim root
Dim logFile
Dim sha
Dim versionDir
Dim command
Dim python
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
If WScript.Arguments.Count <> 1 Then WScript.Quit 2
logFile = WScript.Arguments(0)
If InStr(logFile, """") > 0 Then WScript.Quit 2
root = fso.GetParentFolderName(WScript.ScriptFullName)
If Not fso.FileExists(root & "\current.txt") Then WScript.Quit 3
sha = FirstLine(root & "\current.txt")
If Not IsSha(sha) Then WScript.Quit 3
versionDir = root & "\" & sha
If Not fso.FileExists(versionDir & "\INSTALLED_REF") Then WScript.Quit 3
shell.CurrentDirectory = versionDir
' P49-18: the interpreter is python.txt, written by room.install before this file was published. No fallback.
If Not fso.FileExists(root & "\python.txt") Then WScript.Quit 4
python = FirstLine(root & "\python.txt")
If Not IsPython(python) Then WScript.Quit 4
If fso.FileExists(versionDir & "\room\host.py") Then
    command = """" & python & """ -u -m room.host"
Else
    command = """" & python & """ -u -m room.switchboard"
End If
WScript.Quit shell.Run("cmd.exe /c """ & command & " >> """ & logFile & """ 2>&1""", 0, True)

Function FirstLine(path)
    Dim stream
    Set stream = fso.OpenTextFile(path, 1)
    If stream.AtEndOfStream Then
        FirstLine = ""
    Else
        FirstLine = Trim(stream.ReadLine)
    End If
    stream.Close
End Function

Function IsPython(value)
    Dim re
    Set re = New RegExp
    re.Pattern = "^[A-Za-z]:\\[^""]+$"
    IsPython = re.Test(value)
    If IsPython Then IsPython = fso.FileExists(value)
End Function

Function IsSha(value)
    Dim re
    Set re = New RegExp
    re.Pattern = "^[0-9a-f]{40}$"
    IsSha = re.Test(value)
End Function
