# Starts AI-DnD on http://localhost:8000 (or -Port) and opens it in your browser.
#
# Everything is automatic: the first run creates the Python environment and builds the frontend,
# and later runs reinstall packages or rebuild the frontend only when their files have changed.
#   -Build      force a frontend rebuild
#   -NoBrowser  don't open the browser
#   -Port 8001  use another port
# Most people never need these: double-click start.cmd instead.
param([switch]$Build, [switch]$NoBrowser, [int]$Port = 8000)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$url = "http://localhost:$Port"
# Probe 127.0.0.1: Windows PowerShell tries "localhost" over IPv6 first, and the server listens on IPv4 only.
$probe = "http://127.0.0.1:$Port/api/settings"
$venv = Join-Path $root "backend\.venv"
$python = Join-Path $venv "Scripts\python.exe"
$frontend = Join-Path $root "frontend"

function Newest([string[]]$paths) {
    # Latest modification time among these files and folders (Windows PowerShell can't Measure-Object dates).
    $files = foreach ($p in $paths) { if (Test-Path $p) { Get-ChildItem $p -Recurse -File } }
    ($files | Sort-Object LastWriteTime -Descending | Select-Object -First 1).LastWriteTime
}

function Test-Running {
    try { Invoke-WebRequest $probe -UseBasicParsing -TimeoutSec 2 | Out-Null; $true } catch { $false }
}

if (Test-Running) {
    Write-Host "AI-DnD is already running at $url"
    if (-not $NoBrowser) { Start-Process $url }
    exit 0
}

# Python environment: create it once, and reinstall when requirements.txt changes.
$requirements = Join-Path $root "backend\requirements.txt"
$installed = Join-Path $venv ".installed"
if (-not (Test-Path $python)) {
    Write-Host "Creating the Python environment (first run only)..."
    python -m venv $venv
}
if (-not (Test-Path $installed) -or (Get-Item $requirements).LastWriteTime -gt (Get-Item $installed).LastWriteTime) {
    Write-Host "Installing Python packages..."
    & $python -m pip install --disable-pip-version-check -q -r $requirements
    if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
    New-Item -ItemType File -Force $installed | Out-Null
}

# Frontend: install packages when package files change; rebuild when the source is newer than the build.
Push-Location $frontend
try {
    $lock = Join-Path $frontend "node_modules\.package-lock.json"
    if (-not (Test-Path $lock) -or (Newest @("package.json", "package-lock.json")) -gt (Get-Item $lock).LastWriteTime) {
        Write-Host "Installing frontend packages..."
        npm install --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw "npm install failed" }
    }
    $built = Join-Path $frontend "dist\index.html"
    $stale = -not (Test-Path $built) -or
        (Newest @("src", "index.html", "package.json", "vite.config.ts", "tsconfig.json")) -gt (Get-Item $built).LastWriteTime
    if ($Build -or $stale) {
        Write-Host "Building the frontend..."
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "Frontend build failed" }
    }
} finally {
    Pop-Location
}

# Open the browser once the server answers (in the background, so the server can start).
if (-not $NoBrowser) {
    Start-Job -ArgumentList $url, $probe -ScriptBlock {
        param($url, $probe)
        for ($i = 0; $i -lt 60; $i++) {
            try { Invoke-WebRequest $probe -UseBasicParsing -TimeoutSec 2 | Out-Null; Start-Process $url; return } catch { Start-Sleep -Milliseconds 500 }
        }
    } | Out-Null
}

Push-Location (Join-Path $root "backend")
try {
    Write-Host ""
    Write-Host "AI-DnD is running at $url  (close this window or press Ctrl+C to stop)"
    & $python -m uvicorn app.main:app --port $Port
} finally {
    Pop-Location
}
