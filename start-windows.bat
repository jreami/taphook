@echo off
title taphook
cd /d "%~dp0"

if not exist "taphook\__main__.py" goto nofiles

set "PY=py -3"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto run
set "PY=python"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto run
goto nopython

:run
echo Starting taphook. Keep this window open while you use it.
echo Your browser will open in a few seconds.
start "" /b cmd /c "ping -n 4 127.0.0.1 >nul && start http://127.0.0.1:4040/_taphook"
%PY% -m taphook
echo.
echo taphook has stopped. If you see an error above, take a screenshot of it.
goto end

:nofiles
echo The taphook files were not found next to this start file.
echo Right-click taphook.zip, choose "Extract All", then run this from the extracted folder.
goto end

:nopython
echo Python 3.10 or newer was not found.
echo Install it from https://www.python.org/downloads/
echo Downloading the installer is not enough: open it and finish the install.
echo Then double-click this file again.

:end
echo.
pause
