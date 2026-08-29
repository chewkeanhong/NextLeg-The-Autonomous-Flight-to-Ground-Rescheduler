# NextLeg one-command launcher.
#
# Boots the FastAPI backend (port 8000) and the Vite frontend (port 5173)
# SILENTLY IN THIS TERMINAL - no extra windows are spawned. Server output is
# streamed to log files under .nextleg-logs\ so this console stays clean.
#
# Press Ctrl+C in this terminal to gracefully stop both servers.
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
$logs = Join-Path $root ".nextleg-logs"

# Kill a process AND its children (uvicorn --reload and npm each spawn child
# processes that a plain Stop-Process would orphan).
function Stop-ProcessTree([System.Diagnostics.Process]$Process) {
    if ($null -ne $Process -and -not $Process.HasExited) {
        cmd /c "taskkill /PID $($Process.Id) /T /F" 2>&1 | Out-Null
    }
}

# Kill whatever is already listening on a port, so a previous session that
# was never stopped cleanly (terminal window closed directly instead of
# Ctrl+C - the most common way this happens) can never leave a stale
# backend/frontend behind. Without this, THIS launch either fails to bind
# port 8000 outright (uvicorn) or Vite silently falls back to 5174+ while
# the browser still opens :5173 - either way you'd land back on the OLD
# process's already-disrupted/rebooked demo state instead of a fresh one,
# and it would look like the "reset to on-time" step never happened.
function Stop-PortListener([int]$Port) {
    $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    $pids = $conns | Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($procId in $pids) {
        if ($procId -and $procId -ne $PID) {
            Write-Host "[cleanup] Port $Port was still held by a previous run (PID $procId) - stopping it." -ForegroundColor DarkYellow
            cmd /c "taskkill /PID $procId /T /F" 2>&1 | Out-Null
        }
    }
}

Write-Host "=== NextLeg launcher ===" -ForegroundColor Cyan

# --- 0. Reclaim the ports from any previous, not-cleanly-stopped session ---
Stop-PortListener -Port 8000
Stop-PortListener -Port 5173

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

# --- 3. Reseed the demo database -------------------------------------------
# Every launch starts from the pristine seeded schedule so the autonomous
# first disruption (~30s in) always has an on-time watched flight to disrupt.
Write-Host "[db] Reseeding demo database (single traveler: Aiman Hafiz / ATLASKL1)..." -ForegroundColor Green
Push-Location $root
try {
    & $venvPython seed_db.py | Out-Null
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

New-Item -ItemType Directory -Force -Path $logs | Out-Null
$backendLog = Join-Path $logs "backend.log"
$frontendLog = Join-Path $logs "frontend.log"

$backendProcess = $null
$frontendProcess = $null

try {
    # --- 4. Start both servers hidden, attached to THIS terminal -----------
    Write-Host "[backend] Starting on http://127.0.0.1:8000 ..." -ForegroundColor Green
    $backendProcess = Start-Process -FilePath $venvPython `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--reload", "--port", "8000" `
        -WorkingDirectory $root `
        -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput $backendLog -RedirectStandardError (Join-Path $logs "backend.err.log")

    Write-Host "[frontend] Starting on http://localhost:5173 ..." -ForegroundColor Green
    $frontendProcess = Start-Process -FilePath "npm.cmd" `
        -ArgumentList "run", "dev" `
        -WorkingDirectory $frontend `
        -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput $frontendLog -RedirectStandardError (Join-Path $logs "frontend.err.log")

    # --- 5. Give Vite time to bind its port BEFORE opening the browser -----
    if (-not $NoBrowser) {
        Start-Sleep -Seconds 4
        Write-Host "[browser] Opening http://localhost:5173 ..." -ForegroundColor Green
        Start-Process "http://localhost:5173"
    } else {
        Start-Sleep -Seconds 4
    }

    Write-Host ""
    Write-Host "NextLeg is running in this terminal." -ForegroundColor Cyan
    Write-Host "  Backend : http://127.0.0.1:8000  (docs at /docs)"
    Write-Host "  Frontend: http://localhost:5173"
    Write-Host "  Logs    : $logs"
    Write-Host "Press Ctrl+C to stop both servers."

    # --- 6. Keep this terminal alive until a server dies or Ctrl+C ---------
    while (-not $backendProcess.HasExited -and -not $frontendProcess.HasExited) {
        Start-Sleep -Seconds 1
    }
    Write-Host "[run] A server exited unexpectedly - shutting down." -ForegroundColor Red
} finally {
    # Ctrl+C or any failure lands here: kill both process trees.
    Write-Host "[shutdown] Stopping backend and frontend..." -ForegroundColor Yellow
    Stop-ProcessTree $frontendProcess
    Stop-ProcessTree $backendProcess
    Write-Host "[shutdown] Done." -ForegroundColor Yellow
}
