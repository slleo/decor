@echo off
REM Prefer pythonw (no console). Fallback: minimized host cmd that starts python with
REM a *normal* show state (so the GUI is not inherited as SW_SHOWMINIMIZED).
REM Use: run.bat --allow-multiple   to bypass single-instance (debug only)
cd /d "%~dp0"

where pythonw >nul 2>&1
if %ERRORLEVEL%==0 (
  start "" pythonw "%~dp0main.py" %*
  exit /b 0
)

REM Minimized wrapper → `start` without /MIN → GUI shows normally; console stays min
start "DECORHost" /MIN cmd /c "cd /d \"%~dp0\" && start \"DECOR\" python \"%~dp0main.py\" %*"
