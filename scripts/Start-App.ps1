param(
    [int]$Port = 8080,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$LocalPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$SiblingPython = Join-Path (Split-Path -Parent $RepoRoot) "CCTV_keyframes_retrieving\.venv\Scripts\python.exe"

if (Test-Path $LocalPython) {
    $PythonExe = $LocalPython
} elseif (Test-Path $SiblingPython) {
    Write-Host "==> Using existing shared Python environment at $SiblingPython" -ForegroundColor Yellow
    $PythonExe = $SiblingPython
} else {
    throw ".venv not found. Please run .\scripts\Setup-Windows.ps1 first."
}

$env:OPENBLAS_NUM_THREADS = "2"
$env:OMP_NUM_THREADS = "2"
$env:TRAFFIC_PORT = "$Port"

$Url = "http://127.0.0.1:$Port"
Write-Host "==> Starting CCTV Traffic Density at $Url ..." -ForegroundColor Cyan

if (-not $NoBrowser) {
    Start-Job -ScriptBlock {
        param($TargetUrl)
        Start-Sleep -Seconds 2
        Start-Process $TargetUrl
    } -ArgumentList $Url | Out-Null
}

& $PythonExe -m uvicorn app.main:app --host 127.0.0.1 --port $Port --workers 1
