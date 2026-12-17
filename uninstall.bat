@echo off
rem Soundings: double-click to remove it from this computer. It asks before deleting anything.
rem It runs from the TEMP folder, so Windows lets it delete this folder at the end.
set "SCRIPT=%~dp0uninstall.ps1"
cd /d "%TEMP%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%"
pause
