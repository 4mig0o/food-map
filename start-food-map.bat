@echo off
setlocal
title Food Map Launcher
cd /d "%~dp0"
if not exist "%~dp0start-food-map.ps1" goto missing
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-food-map.ps1" %*
if errorlevel 1 goto failed
exit /b 0
:missing
echo START FAILED: start-food-map.ps1 is missing from %~dp0
:failed
echo Please keep this error window open for diagnosis.
pause
exit /b 1
