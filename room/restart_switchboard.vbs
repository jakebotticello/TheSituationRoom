' The installed runtime's Steward restart-helper launcher (G54): `python -u -m room.switchboard_restart run --receipt-file <file>` from the
' SELECTED installed version, no visible window. room.install publishes this file to <install root>\restart_switchboard.vbs, beside
' current.txt and run_switchboard.vbs, so the TSaRSwitchboardRestart task names one stable path and each launch follows the pointer.
' The Scheduler starts this outside the Steward task's process tree, so a restart survives the stop it performs (Project Canon 0.5).
' Run(..., 0, True) is hidden and waits, so the task stays Running for the whole restart and MultipleInstances=IgnoreNew refuses a
' second launch. Arguments: the receipt path, the log path. It never falls back to a checkout: a missing or invalid pointer or
' version is exit 3, a missing or invalid python.txt (the interpreter room.install recorded) exit 4, a refused argument exit 2.
Option Explicit

Dim shell
Dim fso
Dim root
Dim receiptFile
Dim logFile
Dim sha
Dim versionDir
Dim command
Dim python
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
If WScript.Arguments.Count <> 2 Then WScript.Quit 2
receiptFile = WScript.Arguments(0)
logFile = WScript.Arguments(1)
If InStr(receiptFile, """") > 0 Or InStr(logFile, """") > 0 Then WScript.Quit 2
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
command = """" & python & """ -u -m room.switchboard_restart run --receipt-file """ & receiptFile & """"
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
