' The TSaRSwitchboard task's launcher: `python -m room.switchboard` with NO visible console window.
' Run(..., 0, True) is hidden and waits, so the task stays Running while the switchboard runs and MultipleInstances=IgnoreNew refuses the next tick. Argument: the log file path.
Option Explicit

Dim shell
Dim fso
Dim logFile
Dim command
Dim python
Dim pythonFile
Dim stream
Dim re
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
If WScript.Arguments.Count <> 1 Then WScript.Quit 2
logFile = WScript.Arguments(0)
If InStr(logFile, """") > 0 Then WScript.Quit 2
shell.CurrentDirectory = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
' P49-18: this checkout launcher takes the interpreter room.install recorded in %LOCALAPPDATA%\TSaR\app\python.txt. No fallback: exit 4.
pythonFile = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\TSaR\app\python.txt"
If Not fso.FileExists(pythonFile) Then WScript.Quit 4
Set stream = fso.OpenTextFile(pythonFile, 1)
If stream.AtEndOfStream Then WScript.Quit 4
python = Trim(stream.ReadLine)
stream.Close
Set re = New RegExp
re.Pattern = "^[A-Za-z]:\\[^""]+$"
If Not re.Test(python) Then WScript.Quit 4
If Not fso.FileExists(python) Then WScript.Quit 4
command = """" & python & """ -u -m room.switchboard"
WScript.Quit shell.Run("cmd.exe /c """ & command & " >> """ & logFile & """ 2>&1""", 0, True)
