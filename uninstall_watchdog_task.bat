@echo off
REM Remove DECORWatchdog scheduled task (alias: uninstall.bat in release folder)
setlocal
cd /d "%~dp0"
set TASK_NAME=DECORWatchdog

echo Removing scheduled task "%TASK_NAME%" ...
schtasks /Delete /F /TN "%TASK_NAME%"
if errorlevel 1 (
  echo Task not found or delete failed. You can remove it manually in 任务计划程序.
) else (
  echo OK. Task "%TASK_NAME%" removed.
)

REM Optional: stop a running watchdog console process if present
taskkill /IM DECORWatchdog.exe /F >nul 2>&1

echo.
echo Note: DECOR.exe itself is not uninstalled — only the watchdog auto-start task.
pause
endlocal
