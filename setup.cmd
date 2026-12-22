@echo off
cd /d "%~dp0"
set "PY=py -3"
py -3 --version >nul 2>&1
if errorlevel 1 (
  echo Installing Python...
  winget install --id Python.Python.3.12 -e --source winget
  echo.
  echo Close this window and double-click setup.cmd again.
  pause
  exit /b 1
)
if not exist .venv %PY% -m venv .venv || goto failed
.venv\Scripts\python -m pip install -q -r requirements.txt || goto failed
.venv\Scripts\python bridge.py setup || goto failed
.venv\Scripts\python bridge.py login || goto failed
echo.
echo Sending one small test message to each website...
.venv\Scripts\python bridge.py check || goto failed
set "LINK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Twofold Bridge.cmd"
>"%LINK%" echo @start "Twofold Bridge" /min cmd /c ""%~dp0start.cmd""
echo.
echo Done. The bridge starts now and every time you sign in to Windows.
start "Twofold Bridge" cmd /c ""%~dp0start.cmd""
pause
exit /b 0
:failed
echo.
echo Setup stopped. Read the message above, fix it, and run setup.cmd again.
pause
exit /b 1
