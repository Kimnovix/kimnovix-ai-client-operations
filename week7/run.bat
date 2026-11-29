@echo off
setlocal EnableExtensions

REM Switch working directory to the folder containing run.bat (supports spaces and network shares)
pushd "%~dp0"

REM Block running directly inside a ZIP preview. File Explorer, 7-Zip and WinRAR all unpack
REM a double-clicked file into the user's AppData\Local\Temp folder. A normal folder such as
REM C:\Temp\FarmReports\ is allowed.
set "SCRIPT_DIR=%~dp0"
if /I not "%SCRIPT_DIR:\AppData\Local\Temp\=%"=="%SCRIPT_DIR%" goto :zip_warn

REM Step 1: Ensure config.env exists before doing anything else
if exist "config.env" goto :find_python
if exist "config.env.txt" goto :txt_trap

if exist "config.env.example" (
    REM First-time setup: create config.env and open it in Notepad for the farm admin
    copy /Y "config.env.example" "config.env" >nul
    echo.
    echo [FIRST-TIME SETUP] Created config.env from config.env.example.
    echo Fill in your API key, Gmail address, 16-character Gmail App Password,
    echo and manager emails in Notepad, then save and close.
    echo After saving, double-click run.bat again.
    start "" notepad "config.env"
    echo.
    pause
    goto :done
)

echo [SETUP ERROR] Neither config.env nor config.env.example was found in this folder.
pause
goto :done_err

:find_python
REM Step 2: Pick Python in strict priority order:
REM   1) Client's local venv\   2) Client's .venv\   3) Developer's kimnovix-env
set "PYTHON_CMD="
if exist "venv\Scripts\python.exe" set "PYTHON_CMD=%~dp0venv\Scripts\python.exe"
if not defined PYTHON_CMD if exist ".venv\Scripts\python.exe" set "PYTHON_CMD=%~dp0.venv\Scripts\python.exe"
if not defined PYTHON_CMD if exist "%USERPROFILE%\.venvs\kimnovix-env\Scripts\python.exe" set "PYTHON_CMD=%USERPROFILE%\.venvs\kimnovix-env\Scripts\python.exe"
if defined PYTHON_CMD goto :verify_python

REM Step 3: No venv found (fresh client PC). Find system Python 3.10+.
REM Ask the py launcher for 3.13 first: a newer default (3.15) can have its compiled
REM packages blocked by Windows Smart App Control.
set "BASE_PY="
py -3.13 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 set "BASE_PY=py -3.13"
if not defined BASE_PY (
    py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if not errorlevel 1 set "BASE_PY=py -3"
)
if not defined BASE_PY (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if not errorlevel 1 set "BASE_PY=python"
)
if not defined BASE_PY goto :no_python

REM Build a private venv and install requirements via `python -m pip` (avoids Smart App Control blocks on pip.exe)
echo.
echo [FIRST-TIME SETUP] Creating private Python environment (needs internet once)...
%BASE_PY% -m venv "venv"
if errorlevel 1 goto :venv_err

set "PYTHON_CMD=%~dp0venv\Scripts\python.exe"
"%PYTHON_CMD%" -m pip install --upgrade pip >nul 2>&1

:verify_python
REM Confirm the chosen interpreter is Python 3.10 or newer
"%PYTHON_CMD%" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto :no_python

REM Step 3b: Confirm the packages are installed. This also repairs a venv left half-built by
REM an internet drop during the first install, instead of crashing at the menu.
"%PYTHON_CMD%" -c "import anthropic, dotenv, openpyxl" >nul 2>&1
if not errorlevel 1 goto :menu
echo.
echo [SETUP] Installing required packages (needs internet)...
"%PYTHON_CMD%" -m pip install -r "requirements.txt"
if errorlevel 1 goto :pip_err
"%PYTHON_CMD%" -c "import anthropic, dotenv, openpyxl" >nul 2>&1
if errorlevel 1 goto :pip_err

:menu
REM Step 4: Simple launcher menu for non-technical farm staff
echo.
echo ====================================================================
echo   WEEKLY LIVESTOCK DIGEST - FARM ADMIN LAUNCHER
echo ====================================================================
echo   [1] Check settings in config.env
echo   [2] Preview report offline (no email sent)
echo   [3] Send weekly report now
echo   [4] Turn on Monday automatic schedule (Windows Task Scheduler)
echo   [5] Check schedule status and recent log
echo   [6] Turn off Monday automatic schedule
echo   [0] Exit
echo ====================================================================

REM Note: `choice` sets ERRORLEVEL to the 1-based position in /C 1234560 (so '0' = 7).
REM Batch `if errorlevel N` means ">= N", so checks MUST run from highest (7) down to lowest (1).
choice /C 1234560 /N /M "Press a number (1-6, or 0 to exit): "
if errorlevel 7 goto :done
if errorlevel 6 goto :opt_uninstall
if errorlevel 5 goto :opt_status
if errorlevel 4 goto :opt_install
if errorlevel 3 goto :opt_send
if errorlevel 2 goto :opt_preview
if errorlevel 1 goto :opt_check
goto :menu

:opt_check
REM Validate every setting in config.env without sending anything
echo.
"%PYTHON_CMD%" "weekly_livestock_digest.py" --check-config
echo.
pause
goto :menu

:opt_preview
REM Build the KPI tables and HTML preview offline, then open the preview in the browser
echo.
"%PYTHON_CMD%" "weekly_livestock_digest.py" --dry-run
REM Open the preview only after a successful run, so an old preview is never mistaken for this week's
if not errorlevel 1 if exist "digest_preview.html" start "" "digest_preview.html"
echo.
pause
goto :menu

:opt_send
REM Run the full digest (KPIs + AI summary + Gmail delivery)
echo.
"%PYTHON_CMD%" "weekly_livestock_digest.py"
echo.
pause
goto :menu

:opt_install
REM Register the Monday scheduled task in Windows Task Scheduler
echo.
"%PYTHON_CMD%" "weekly_livestock_digest.py" --install-task
echo.
pause
goto :menu

:opt_status
REM Print the last sent week and last 5 lines of digest.log
echo.
"%PYTHON_CMD%" "weekly_livestock_digest.py" --status
echo.
pause
goto :menu


:opt_uninstall
REM Remove the Monday scheduled task (for example before moving the tool to another PC)
echo.
"%PYTHON_CMD%" "weekly_livestock_digest.py" --uninstall-task
echo.
pause
goto :menu

REM ---------------------- Plain-English Error Screens ----------------------
:zip_warn
echo.
echo [SETUP ERROR] You opened run.bat from inside a ZIP file preview.
echo Right-click the ZIP file, click "Extract All...", open the extracted
echo folder, and double-click run.bat from there.
echo.
pause
goto :done_err

:txt_trap
echo.
echo [SETUP ERROR] Windows Notepad saved your settings as "config.env.txt".
echo In File Explorer, click View ^> Show ^> File name extensions, rename
echo "config.env.txt" to "config.env", then double-click run.bat again.
echo.
pause
goto :done_err

:no_python
echo.
echo [SETUP ERROR] Python 3.10 or newer (3.13 recommended) was not found.
echo Install Python 3.13 from https://www.python.org/downloads/
echo Tick "Add python.exe to PATH" during installation, then run this again.
echo.
pause
goto :done_err

:venv_err
echo.
echo [SETUP ERROR] Could not create the local Python environment.
echo Check that you have write permission in this folder and try again.
echo.
pause
goto :done_err

:pip_err
echo.
echo [SETUP ERROR] Could not install required packages from requirements.txt.
echo Check your internet connection and run this again. If it keeps failing,
echo delete the "venv" folder in this folder and run this again.
echo.
pause
goto :done_err

:done_err
popd
exit /b 1

:done
popd
exit /b 0