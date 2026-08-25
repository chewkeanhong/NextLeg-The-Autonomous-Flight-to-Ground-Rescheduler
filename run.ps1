# NextLeg one-command launcher.
#
# Boots the FastAPI backend (port 8000) and the Vite frontend (port 5173) with
# a single command, performing first-run setup automatically. All ports,
# parameters, and behavior are identical to running the steps by hand.
#
# Usage:
#   .\run.ps1              # setup if needed, then start both servers
#   .\run.ps1 -Reinstall   # force reinstall of backend + frontend deps
#   .\run.ps1 -NoBrowser   # don't auto-open the dashboard in a browser

param(
    [switch]$Reinstall,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$frontend = Join-Path $root "frontend"
$venvPython = Join-Path $root ".venv\Scripts\python.exe"

Write-Host "=== NextLeg launcher ===" -ForegroundColor Cyan

# --- 1. Backend setup (only when missing, or forced) -----------------------
if ($Reinstall -or -not (Test-Path $venvPython)) {
    Write-Host "[backend] Creating virtual environment + installing deps..." -ForegroundColor Yellow
    Push-Location $root
    try {
        if (-not (Test-Path $venvPython)) { uv venv }
        uv pip install -p .venv\Scripts\python.exe -r requirements.txt
    } finally {
        Pop-Location
    }
} else {
    Write-Host "[backend] Virtual environment present - skipping setup." -ForegroundColor DarkGray
}

# --- 2. Frontend setup (only when missing, or forced) ----------------------
if ($Reinstall -or -not (Test-Path (Join-Path $frontend "node_modules"))) {
    Write-Host "[frontend] Installing npm dependencies..." -ForegroundColor Yellow
    Push-Location $frontend
    try {
        npm install
    } finally {
        Pop-Location
    }
} else {
    Write-Host "[frontend] node_modules present - skipping install." -ForegroundColor DarkGray
}

# --- 3. Launch both servers, each in its own window ------------------------
# Every launch starts from the pristine seeded schedule so the autonomous
# first disruption (~30s in) always has an on-time watched flight to disrupt.
Write-Host "[db] Reseeding demo database (single traveler: Aiman Hafiz / ATLASKL1)..." -ForegroundColor Green
Push-Location $root
try {
    & $venvPython seed_db.py
} finally {
    Pop-Location
}

# The agents call their own mock provider APIs on loopback. Corporate proxy
# environment variables (HTTP_PROXY etc.) inherited by the backend process
# would route those calls through the proxy and break Grab/KTM reschedules,
# so scrub them and pin the internal base URL before spawning.
$env:HTTP_PROXY = ""
$env:HTTPS_PROXY = ""
$env:ALL_PROXY = ""
$env:NO_PROXY = "127.0.0.1,localhost"
$env:NEXTLEG_SIMULATION_ENABLED = "true"
$env:NEXTLEG_INTERNAL_BASE_URL = "http://127.0.0.1:8000"

Write-Host "[run] Starting backend on http://127.0.0.1:8000 ..." -ForegroundColor Green
Start-Process -FilePath "powershell" -ArgumentList @(
    "-NoExit", "-Command",
    "cd `"$root`"; .\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000"
)

Write-Host "[run] Starting frontend on http://localhost:5173 ..." -ForegroundColor Green
Start-Process -FilePath "powershell" -ArgumentList @(
    "-NoExit", "-Command",
    "cd `"$frontend`"; npm run dev"
)

# --- 4. Open the dashboard once Vite has had time to boot ------------------
if (-not $NoBrowser) {
    Start-Sleep -Seconds 5
    Start-Process "http://localhost:5173"
}

Write-Host ""
Write-Host "NextLeg is starting in two new windows." -ForegroundColor Cyan
Write-Host "  Scenario: Aiman Hafiz - SIN->KUL MH603 (ATLASKL1), Grand Hyatt KL"
Write-Host "  Backend : http://127.0.0.1:8000  (docs at /docs)"
Write-Host "  Frontend: http://localhost:5173"
Write-Host "Close those windows to stop the servers."
