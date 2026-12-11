@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ==========================================
echo DECOR One-Click Build
echo Windows 10/11 x64
echo ==========================================
echo.

set "PYTHON_CMD=python"
where python >nul 2>&1
if errorlevel 1 (
  set "PYTHON_CMD=py"
  py --version >nul 2>&1
  if errorlevel 1 (
    echo ERROR: Python not found
    echo.
    echo Please install Python 3.10 or later from:
    echo https://www.python.org/downloads/
    echo.
    echo During installation, check: Add Python to PATH
    echo.
    echo After installation, close and reopen this window and try again.
    pause
    exit /b 1
  )
  echo INFO: Using Python launcher
)

echo [1/5] Installing dependencies and PyInstaller...
%PYTHON_CMD% -m pip install -r requirements.txt pyinstaller -q
if errorlevel 1 (
  echo ERROR: Dependency installation failed
  pause
  exit /b 1
)

echo [2/5] Cleaning old artifacts...
if exist "build" rmdir /s /q "build"
if exist "dist\DECOR" rmdir /s /q "dist\DECOR"
if exist "dist\DECORWatchdog.exe" del /f /q "dist\DECORWatchdog.exe"
if exist "dist\DECORWatchdog" rmdir /s /q "dist\DECORWatchdog"

echo [3/5] Building main application DECOR.exe...
%PYTHON_CMD% -m PyInstaller --noconfirm --clean marine_console.spec
if errorlevel 1 (
  echo ERROR: Main application build failed
  pause
  exit /b 1
)

set "OUT=dist\DECOR"
if not exist "%OUT%" (
  echo ERROR: Output directory not found
  pause
  exit /b 1
)

echo [4/5] Building watchdog DECORWatchdog.exe...
%PYTHON_CMD% -m PyInstaller --noconfirm --clean --distpath "%OUT%" watchdog.spec
if errorlevel 1 (
  echo ERROR: Watchdog build failed
  pause
  exit /b 1
)
if not exist "%OUT%\DECORWatchdog.exe" (
  echo ERROR: DECORWatchdog.exe not generated
  pause
  exit /b 1
)
echo OK: DECORWatchdog.exe included

echo [5/5] Assembling release...
if not exist "%OUT%\script" xcopy /e /i /y "script" "%OUT%\script" >nul
if not exist "%OUT%\resources" xcopy /e /i /y "resources" "%OUT%\resources" >nul
if not exist "%OUT%\app" xcopy /e /i /y "app\i18n" "%OUT%\app\i18n" >nul
if not exist "%OUT%\logs" mkdir "%OUT%\logs"
if not exist "%OUT%\data" mkdir "%OUT%\data"

copy /y "install_watchdog_task.bat" "%OUT%\install_watchdog_task.bat" >nul
copy /y "uninstall_watchdog_task.bat" "%OUT%\uninstall_watchdog_task.bat" >nul
copy /y "install_watchdog_task.bat" "%OUT%\install.bat" >nul
copy /y "uninstall_watchdog_task.bat" "%OUT%\uninstall.bat" >nul
copy /y "release_readme.txt" "%OUT%\README.txt" >nul
echo OK: README.txt included

set "CSLIB_SRC=%~dp0..\CS100M\CSStudio6Lib\64"
if exist "%CSLIB_SRC%\CSStudio6Lib.dll" (
  if not exist "%OUT%\lib\CSStudio6Lib\64" mkdir "%OUT%\lib\CSStudio6Lib\64"
  copy /y "%CSLIB_SRC%\CSStudio6Lib.dll" "%OUT%\lib\CSStudio6Lib\64\CSStudio6Lib.dll" >nul
  echo OK: CSStudio6Lib.dll included
) else (
  echo INFO: CSStudio6Lib.dll not found - skipped
)

if exist "build" rmdir /s /q "build"
if exist "dist\DECORWatchdog.exe" del /f /q "dist\DECORWatchdog.exe"
if exist "dist\DECORWatchdog" rmdir /s /q "dist\DECORWatchdog"

echo.
echo ==========================================
echo Build Completed Successfully
echo ==========================================
echo.
echo Release location:
echo %CD%\%OUT%\
echo.
echo Main application:
echo DECOR.exe
echo.
echo Watchdog (optional):
echo DECORWatchdog.exe
echo.
echo Documentation:
echo README.txt
echo.
echo Quick Start:
echo 1. Copy entire DECOR folder to target machine
echo 2. Read README.txt for instructions
echo 3. Double-click DECOR.exe to launch
echo 4. For unattended operation: run install.bat
echo 5. For Analyzer: register DLL per README.txt
echo.
echo ==========================================
echo.
explorer "%CD%\%OUT%"
pause
endlocal
