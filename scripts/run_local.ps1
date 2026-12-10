param(
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 3000
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    python -m venv .venv
    & ".venv\Scripts\pip.exe" install --upgrade pip
    & ".venv\Scripts\pip.exe" install -r requirements.txt
}

if (-not (Test-Path "data\enterprise.db") -or ((Get-Item "data\enterprise.db").Length -eq 0)) {
    & ".venv\Scripts\python.exe" scripts\seed_db.py
}

Set-Location (Join-Path $Root "frontend")
if (-not (Test-Path "node_modules")) {
    npm ci
}
if (-not (Test-Path ".next")) {
    npm run build
}

Set-Location $Root
$backendProc = Start-Process -FilePath (Join-Path $Root ".venv\Scripts\uvicorn.exe") `
    -ArgumentList "api.main:app", "--host", "127.0.0.1", "--port", "$BackendPort" `
    -WorkingDirectory $Root `
    -PassThru

try {
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$BackendPort/health" -TimeoutSec 2 -UseBasicParsing
            if ($resp.StatusCode -eq 200) { break }
        } catch {
            Start-Sleep -Seconds 1
        }
    }

    Write-Host "Control Tower Dashboard: http://127.0.0.1:$FrontendPort"
    Write-Host "FastAPI Backend Docs:    http://127.0.0.1:$BackendPort/docs"
    Set-Location (Join-Path $Root "frontend")
    $env:BACKEND_INTERNAL_URL = "http://127.0.0.1:$BackendPort"
    npm run start -- -H 127.0.0.1 -p "$FrontendPort"
} finally {
    if ($backendProc -and -not $backendProc.HasExited) {
        Stop-Process -Id $backendProc.Id -Force -ErrorAction SilentlyContinue
    }
}
