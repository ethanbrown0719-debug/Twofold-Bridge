@echo off
title Twofold Bridge
cd /d "%~dp0"
.venv\Scripts\python bridge.py run
echo.
echo The bridge stopped. Close this window, or press a key to start it again.
pause
"%~f0"
