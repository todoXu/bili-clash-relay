@echo OFF
chcp 65001 >nul
setlocal EnableExtensions
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "BASE=%~dp0"

set "PY="
if exist "%BASE%python_embed\python.exe" set "PY=%BASE%python_embed\python.exe"
if not defined PY (
    echo ERROR: python_embed\python.exe not found next to this launcher.
    pause
    exit /b 1
)
if not exist "%BASE%bili_relay.py" (
    echo ERROR: bili_relay.py not found next to this launcher.
    pause
    exit /b 1
)

:BEGIN
cls
echo Using Python: %PY%
"%PY%" --version 2>nul
echo.
echo press a number
echo 1: run in console
echo 2: run in background and add to startup folder
echo 3: open startup folder
echo 4: open relay status page
echo 5: edit config
echo 6: open log
echo 7: stop background relay
echo 8: remove from startup
choice /N /C:12345678 /M "press a number"
IF ERRORLEVEL ==8 GOTO EIGHT
IF ERRORLEVEL ==7 GOTO SEVEN
IF ERRORLEVEL ==6 GOTO SIX
IF ERRORLEVEL ==5 GOTO FIVE
IF ERRORLEVEL ==4 GOTO FOUR
IF ERRORLEVEL ==3 GOTO THREE
IF ERRORLEVEL ==2 GOTO TWO
IF ERRORLEVEL ==1 GOTO ONE
GOTO END

:ONE
echo you have pressed one
"%PY%" "%BASE%bili_relay.py"
GOTO END

:TWO
echo you have pressed two
"%PY%" "%BASE%bili_relay.py" --install-startup
GOTO END

:THREE
echo you have pressed three
explorer shell:startup
GOTO END

:FOUR
echo you have pressed four
start "" "http://127.0.0.1:7899/"
GOTO END

:FIVE
echo you have pressed five
if exist "%BASE%bili_relay_config.json" (
    start "" notepad "%BASE%bili_relay_config.json"
) else (
    echo Config file not found.
)
GOTO END

:SIX
echo you have pressed six
if exist "%BASE%bili_relay.log" (
    start "" notepad "%BASE%bili_relay.log"
) else (
    echo Log file not found.
)
GOTO END

:SEVEN
echo you have pressed seven
"%PY%" "%BASE%bili_relay.py" --stop
GOTO END

:EIGHT
echo you have pressed eight
"%PY%" "%BASE%bili_relay.py" --remove-startup
GOTO END

:END
echo.
echo all tasks are finished.
pause
