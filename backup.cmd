@echo off
rem Save a copy of all your campaigns to data\backups\ (safe to run while the app is open).
cd /d "%~dp0"
if not exist "data\aidnd.sqlite3" (
  echo No campaign database found at data\aidnd.sqlite3 yet.
  pause
  exit /b 1
)
if not exist "backend\.venv\Scripts\python.exe" (
  echo Run start.cmd once first to set up the app.
  pause
  exit /b 1
)
"backend\.venv\Scripts\python.exe" -c "import sqlite3, pathlib, datetime; d = pathlib.Path('data/backups'); d.mkdir(parents=True, exist_ok=True); out = d / ('aidnd-' + datetime.datetime.now().strftime('%%Y-%%m-%%d_%%H-%%M-%%S') + '.sqlite3'); src = sqlite3.connect('data/aidnd.sqlite3'); dst = sqlite3.connect(out); src.backup(dst); dst.close(); src.close(); print('Saved', out)"
pause
