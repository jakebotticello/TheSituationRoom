' The installed runtime's room launcher: `python -u -m room --room <id>` from the SELECTED installed version, no visible window.
' room.install publishes this file to <install root>\run_room.vbs, beside current.txt, so a room's task names one stable path and
' each launch follows the pointer. A running daemon keeps the version it started from. Run(..., 0, True) is hidden and waits, so
' the task stays Running while the room runs and MultipleInstances=IgnoreNew refuses the next tick.
' Arguments: room id, log file. It never falls back to a checkout: a missing or invalid pointer or version is exit 3, a missing or
' invalid python.txt (the interpreter room.install recorded) exit 4, a refused argument exit 2. `tsar` is accepted: it resolves through its registry row like any room.
' Every launch appends two lines to the log file, "run_room <stamp> <room id> START" and "... EXIT <code>", for exits 2 and 3 as
' well as Python's: the room's own log lines carry no date, so a launch that never reached Python was invisible (P23-75). Only a
' time, the room id and a code are written; a log that cannot be opened is skipped, never a reason to fail the launch. The log
' path is absolute, as the tasks pass it. A call with the wrong argument count has no log path: it exits 2 unlogged.
Option Explicit

Dim shell
Dim fso
Dim root
Dim roomId
Dim logFile
Dim sha
Dim versionDir
Dim command
Dim python
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
If WScript.Arguments.Count <> 2 Then WScript.Quit 2
roomId = WScript.Arguments(0)
logFile = WScript.Arguments(1)
Log "START"
If Not IsRoomId(roomId) Then Finish 2
If InStr(logFile, """") > 0 Then Finish 2
root = fso.GetParentFolderName(WScript.ScriptFullName)
If Not fso.FileExists(root & "\current.txt") Then Finish 3
sha = FirstLine(root & "\current.txt")
If Not IsSha(sha) Then Finish 3
versionDir = root & "\" & sha
If Not fso.FileExists(versionDir & "\INSTALLED_REF") Then Finish 3
shell.CurrentDirectory = versionDir
' P49-18: the interpreter is python.txt, beside current.txt, written by room.install before this file was published. No fallback.
python = FirstLine(root & "\python.txt")
If Not IsPython(python) Then Finish 4
' G98 B pilot: tsar's daemon allocates small objects with the Windows heap, not pymalloc's arenas (private 1.79 GB, 58% of its arenas
' free but pinned). This file is shared by every installed room, so only tsar gets it. Rollback: land a reviewed removal, install, restart.
If roomId = "tsar" Then shell.Environment("PROCESS")("PYTHONMALLOC") = "malloc"
command = """" & python & """ -u -m room --room " & roomId
Finish shell.Run("cmd.exe /c """ & command & " >> """ & logFile & """ 2>&1""", 0, True)

Sub Finish(code)
    Log "EXIT " & code
    WScript.Quit code
End Sub

Sub Log(text)
    On Error Resume Next
    Dim stream, who
    who = "?"
    If IsRoomId(roomId) Then who = roomId
    Set stream = fso.OpenTextFile(logFile, 8, True)
    stream.WriteLine "run_room " & Stamp() & " " & who & " " & text
    stream.Close
End Sub

Function Stamp()
    Dim t
    t = Now
    Stamp = Year(t) & "-" & Two(Month(t)) & "-" & Two(Day(t)) & " " & Two(Hour(t)) & ":" & Two(Minute(t)) & ":" & Two(Second(t))
End Function

Function Two(n)
    Two = Right("0" & n, 2)
End Function

Function FirstLine(path)
    Dim stream
    FirstLine = ""
    ' A pointer that cannot be read (an install flipping it) is "invalid", so IsSha refuses it and the launch logs EXIT 3.
    On Error Resume Next
    Set stream = fso.OpenTextFile(path, 1)
    If Err.Number <> 0 Then Exit Function
    If Not stream.AtEndOfStream Then FirstLine = Trim(stream.ReadLine)
    stream.Close
End Function

Function IsRoomId(value)
    Dim re
    Set re = New RegExp
    re.Pattern = "^[a-z][a-z0-9_]{0,63}$"
    IsRoomId = re.Test(value)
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
