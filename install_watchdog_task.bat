@echo off
REM Register a Windows logon task for DECORWatchdog.exe (no Python on target).
REM Place this bat next to DECOR.exe / DECORWatchdog.exe.
setlocal
cd /d "%~dp0"

set TASK_NAME=DECORWatchdog
set WD=%~dp0DECORWatchdog.exe

if not exist "%WD%" (
  echo [错误] 未找到 DECORWatchdog.exe
  echo 请先执行 build_exe.bat，再拷贝发布目录到本机。
  pause
  exit /b 1
)

echo Creating scheduled task "%TASK_NAME%" ...
schtasks /Create /F /TN "%TASK_NAME%" /SC ONLOGON /RL LIMITED ^
  /TR "\"%WD%\" --interval 30" ^
  /DELAY 0001:00

if errorlevel 1 (
  echo Failed. Try run as the site login user, or create the task in 任务计划程序.
  pause
  exit /b 1
)

echo.
echo OK. Task "%TASK_NAME%" starts watchdog at user logon.
echo Watchdog relaunches DECOR.exe --autostart when heartbeat is stale.
echo.
echo Uninstall: uninstall.bat
pause
endlocal
