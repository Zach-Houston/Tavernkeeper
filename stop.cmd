@echo off
rem Stop AI-DnD if it's running (whatever window it was started from).
rem Optional: a port number, if you started it with run.ps1 -Port.
set PORT=%1
if "%PORT%"=="" set PORT=8000
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$c = Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue;" ^
  "if ($c) { $c | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }; 'AI-DnD stopped.' } else { 'AI-DnD is not running.' }"
timeout /t 3 >nul
