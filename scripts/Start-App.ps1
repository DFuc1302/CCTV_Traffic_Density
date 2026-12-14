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
    Write-Host "==> Tạm dùng chung môi trường Python sẵn có tại $SiblingPython" -ForegroundColor Yellow
    $PythonExe = $SiblingPython
} else {
    throw "Chưa tìm thấy .venv. Hãy chạy .\scripts\Setup-Windows.ps1 trước."
}

$env:OPENBLAS_NUM_THREADS = "2"
$env:OMP_NUM_THREADS = "2"
$env:TRAFFIC_PORT = "$Port"

$Url = "http://127.0.0.1:$Port"
Write-Host "==> Khởi động CCTV Traffic Density tại $Url ..." -ForegroundColor Cyan

if (-not $NoBrowser) {
    Start-Job -ScriptBlock {
        param($TargetUrl)
        Start-Sleep -Seconds 2
        Start-Process $TargetUrl
    } -ArgumentList $Url | Out-Null
}

& $PythonExe -m uvicorn app.main:app --host 127.0.0.1 --port $Port --workers 1
