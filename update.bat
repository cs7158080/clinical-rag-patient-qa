@echo off
setlocal
rem Update an installed copy from a release ZIP (F9). Run by the developer (remote desktop).
rem   update.bat [path\to\ClinicalQA-....zip]   - or drag the ZIP onto this file;
rem                                               no argument = newest ClinicalQA-*.zip here
rem   update.bat /rollback                       - restore the code saved by the last update
rem Keeps data\ (DB, reid_map.json), logs\, models\ (unless the ZIP has one), .env, config.yaml.

rem This file is itself replaced by the update, so it runs from a copy in %TEMP%.
if /i "%~2"=="__fromtemp" goto run
set "TMPBAT=%TEMP%\ClinicalQA-update-%RANDOM%.bat"
copy /y "%~f0" "%TMPBAT%" >nul
if errorlevel 1 (
    echo ERROR: could not copy update.bat to %TEMP%.
    pause
    exit /b 1
)
"%TMPBAT%" "%~1" __fromtemp "%~dp0"

:run
set "ROOT=%~3"
cd /d "%ROOT%"
set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo ERROR: %PY% not found - this folder was never set up. Run setup.bat instead.
    pause
    set "RC=1"
    goto done
)
if /i "%~1"=="/rollback" goto rollback

echo [1/2] Replacing the application files...
"%PY%" -m app.updater apply "%~1"
if errorlevel 1 goto failed

echo [2/2] Running setup (dependencies, database, shortcut, reminder)...
call "%ROOT%setup.bat" /quiet
if errorlevel 1 goto setup_failed

echo.
echo Update complete.
"%PY%" -m app.updater notify ok
pause
set "RC=0"
goto done

:setup_failed
echo.
echo Setup failed after the files were replaced - restoring the previous version...
"%PY%" -m app.updater rollback --auto
if errorlevel 1 goto restore_failed
call "%ROOT%setup.bat" /quiet
if errorlevel 1 echo WARNING: setup of the restored version failed too - see the messages above.
"%PY%" -m app.updater notify rolledback
pause
set "RC=1"
goto done

:rollback
echo Restoring the version saved by the last update...
"%PY%" -m app.updater rollback
if errorlevel 1 goto failed
call "%ROOT%setup.bat" /quiet
if errorlevel 1 goto failed
"%PY%" -m app.updater notify rollback_ok
pause
set "RC=0"
goto done

:restore_failed
echo.
echo CRITICAL: the automatic restore failed. The backups are in %ROOT%backups
:failed
echo.
echo Update did not complete. See the message above.
"%PY%" -m app.updater notify failed
pause
set "RC=1"
goto done

:done
rem Leave the batch context first, then delete this temp copy and return its exit code.
(goto) 2>nul & del "%~f0" & exit /b %RC%
