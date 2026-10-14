@echo off
rem Start AI-DnD and open it in your browser. Double-click this file.
rem Rebuilds the frontend and reinstalls packages automatically when needed.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*
if errorlevel 1 pause
