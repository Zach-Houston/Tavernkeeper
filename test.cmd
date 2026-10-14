@echo off
rem Run the backend tests and check that the frontend builds.
cd /d "%~dp0"
if not exist "backend\.venv\Scripts\python.exe" (
  echo Run start.cmd once first to set up the app.
  pause
  exit /b 1
)
echo === Backend tests ===
"backend\.venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r backend\requirements-dev.txt
pushd backend
.venv\Scripts\python -m pytest -q
set BACKEND=%errorlevel%
popd
echo.
echo === Frontend build ===
pushd frontend
call npm run build
set FRONTEND=%errorlevel%
popd
echo.
set RESULT=All checks passed.
if not %BACKEND%==0 set RESULT=Backend tests failed: see the output above.
if not %FRONTEND%==0 set RESULT=Frontend build failed: see the output above.
echo %RESULT%
pause
