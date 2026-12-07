@echo off
rem The Room's native window. Double-click this. A second double-click brings the running one forward.
setlocal
set "HERE=%~dp0"
if not exist "%HERE%.venv\Scripts\pythonw.exe" (
  call "%HERE%setup.cmd" || (pause & exit /b 1)
)
cd /d "%HERE%.."
start "" "%HERE%.venv\Scripts\pythonw.exe" -m frame %*
