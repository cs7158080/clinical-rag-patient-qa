@echo off
setlocal
rem Usage: setup.bat [/quiet]   (/quiet = no pause at the end; used by update.bat)
cd /d "%~dp0"
set "QUIET="
if /i "%~1"=="/quiet" set "QUIET=1"

echo [1/6] Checking for uv...
where uv >nul 2>nul
if %errorlevel%==0 goto uv_ready
echo uv not found. Installing uv (no admin rights required)...
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
if errorlevel 1 goto fail
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
:uv_ready

echo [2/6] Installing Python and dependencies (first run may take a few minutes)...
uv sync
if errorlevel 1 goto fail

echo [3/6] Checking NER model...
if not exist "models\heBERT_NER_onnx\model.onnx" (
    echo ERROR: models\heBERT_NER_onnx\model.onnx not found.
    echo Make sure the models folder was copied together with the project.
    goto fail
)

rem .env must exist before step 4: app.setup db loads the config, which needs the keys.
if not exist ".env" (
    copy .env.example .env >nul
    echo.
    echo A new .env file was created. Notepad will now open -
    echo paste your API keys, save the file, and close Notepad.
    notepad .env
)

echo [4/6] Initializing database...
uv run python -m app.setup db
if errorlevel 1 goto fail

echo [5/6] Creating desktop shortcut...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0create_shortcut.ps1"
if errorlevel 1 goto fail

echo [6/6] Scheduling the daily load reminder...
rem A reminder problem must never fail setup (update.bat would roll the update back).
uv run python -m app.reminder register
if errorlevel 1 echo WARNING: the daily load reminder was not scheduled - see above. Setup continues.

echo.
echo Setup complete. Double-click the desktop icon to open the application.
echo (Developers: start.bat still runs it with a console.)
if not defined QUIET pause
exit /b 0

:fail
echo.
echo Setup failed. See the error message above.
if not defined QUIET pause
exit /b 1
