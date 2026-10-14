# Starts AI-DnD on http://localhost:8000.
# First run sets up the Python venv and builds the frontend. Pass -Build to rebuild the frontend.
param([switch]$Build)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$venv = Join-Path $root "backend\.venv"
$python = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Host "Creating Python virtual environment..."
    python -m venv $venv
    & $python -m pip install -r (Join-Path $root "backend\requirements.txt")
}

if ($Build -or -not (Test-Path (Join-Path $root "frontend\dist\index.html"))) {
    Write-Host "Building frontend..."
    Push-Location (Join-Path $root "frontend")
    try {
        npm install
        npm run build
    } finally {
        Pop-Location
    }
}

Push-Location (Join-Path $root "backend")
try {
    Write-Host "AI-DnD running at http://localhost:8000"
    & $python -m uvicorn app.main:app --port 8000
} finally {
    Pop-Location
}
