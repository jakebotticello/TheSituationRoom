@echo off
rem Builds frame\.venv and installs the pinned packages. run.cmd calls this on first use; safe to re-run.
rem Python: the interpreter room.install recorded on the first line of %LOCALAPPDATA%\TSaR\app\python.txt when that line names a file, else
rem "python" on PATH. A window or Explorer opened before Python was installed has a stale PATH, so PATH alone is not enough.
rem The pointer is only ever a quoted executable path here, never run as command text.
setlocal
set "HERE=%~dp0"
set "PY=python"
set "PYTXT=%LOCALAPPDATA%\TSaR\app\python.txt"
if exist "%PYTXT%" set /p "PY="<"%PYTXT%"
if not "%PY%"=="python" if not exist "%PY%" echo frame setup: python.txt names no file; trying python on PATH.
if not "%PY%"=="python" if not exist "%PY%" set "PY=python"
if not exist "%HERE%.venv\Scripts\python.exe" (
  "%PY%" -m venv "%HERE%.venv" || (echo frame setup: could not create the venv; no usable python in python.txt or on PATH. & exit /b 1)
)
"%HERE%.venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r "%HERE%requirements.txt" || (
  echo frame setup: pip install failed. & exit /b 1
)
echo frame setup: ready.
