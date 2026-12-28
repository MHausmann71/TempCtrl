@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "rpi=pi@heater.fritz.box"
set "parent=/home/pi/python"
set "target=%parent%/TempCtrl"
if not "%~2"=="" goto usage
if /i "%~1"=="-b" goto prepare
if not "%~1"=="" goto usage

:prepare
if not exist "%~dp0tempctrl\tctrlmain.py" (
    echo Bitte dieses Skript im TempCtrl-Projektordner ablegen. 1>&2
    exit /b 1
)
where ssh.exe >nul 2>nul || goto missing
where scp.exe >nul 2>nul || goto missing
where robocopy.exe >nul 2>nul || goto missing

rem SCP has no exclude option. Prepare a local copy before touching the Pi.
set "stage=%TEMP%\TempCtrl-copy-%RANDOM%-%RANDOM%"
mkdir "%stage%" || exit /b 1
rem Device settings live outside the release. Never stage a local copy or simulation settings.
robocopy "%~dp0." "%stage%\TempCtrl" /E /XJ /R:1 /W:1 /XD sim_config .git .venv .idea __pycache__ /XF tempctrl_app_setup.yaml .git *.pyc *.pyo /NFL /NDL /NJH /NJS /NP
if errorlevel 8 goto failed

if /i "%~1"=="-b" goto backup
ssh.exe -T "%rpi%" "set -eu; mkdir -p '%parent%'; test ! -L '%target%'; test ! -e '%target%' || test -d '%target%'"
if errorlevel 1 goto failed
goto upload

:backup
ssh.exe -T "%rpi%" "set -eu; mkdir -p '%parent%'; dir='%target%'; test ! -L \"$dir\"; if [ -e \"$dir\" ]; then test -d \"$dir\"; old=${dir}_$(date +%%Y-%%m-%%d_%%H-%%M-%%S); if [ -e \"$old\" ] || [ -L \"$old\" ]; then echo Backup-exists: \"$old\" >&2; exit 1; fi; mv -T -- \"$dir\" \"$old\"; echo Backup: \"$old\"; fi"
if errorlevel 1 goto failed

:upload
scp.exe -r "%stage%\TempCtrl" "%rpi%:%parent%/"
if errorlevel 1 goto failed
echo Kopiert nach %rpi%:%target%
echo Geraeteeinstellungen bleiben in ~/.config/TempCtrl/tempctrl_app_setup.yaml auf dem Pi.
set "result=0"
goto cleanup

:failed
echo Kopieren fehlgeschlagen. Ein bereits angelegtes Backup bleibt erhalten. 1>&2
set "result=1"

:cleanup
rmdir /s /q "%stage%"
exit /b %result%

:missing
echo ssh.exe, scp.exe und robocopy.exe werden benoetigt. 1>&2
exit /b 1

:usage
echo Aufruf: %~nx0 [-b]
echo   -b  Vorhandenen Zielordner vor dem Kopieren mit Datum und Uhrzeit umbenennen.
exit /b 2
