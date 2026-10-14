@echo off
rem For working on the code: backend and frontend with live reload, in two windows.
rem Opens http://localhost:5173 (the frontend dev server, which forwards /api to the backend).
cd /d "%~dp0"
if not exist "backend\.venv\Scripts\python.exe" (
  echo Run start.cmd once first to set up the app.
  pause
  exit /b 1
)
start "AI-DnD backend (live reload)" cmd /k "cd /d "%~dp0backend" && .venv\Scripts\python -m uvicorn app.main:app --reload --port 8000"
start "AI-DnD frontend (live reload)" cmd /k "cd /d "%~dp0frontend" && npm run dev"
timeout /t 4 >nul
start "" http://localhost:5173
