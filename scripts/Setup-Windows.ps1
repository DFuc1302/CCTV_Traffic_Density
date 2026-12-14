param(
    [switch]$CpuOnly,
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

Write-Host "==> Creating virtual environment .venv at $RepoRoot\.venv ..." -ForegroundColor Cyan
& $Python -m venv .venv
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"

& $VenvPython -m pip install --upgrade pip

if ($CpuOnly) {
    Write-Host "==> Installing PyTorch (CPU)..." -ForegroundColor Cyan
    & $VenvPython -m pip install torch torchvision
} else {
    Write-Host "==> Installing PyTorch (CUDA 12.6)..." -ForegroundColor Cyan
    & $VenvPython -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu126
}

Write-Host "==> Installing minimal dependencies from requirements.txt..." -ForegroundColor Cyan
& $VenvPython -m pip install -r (Join-Path $RepoRoot "requirements.txt")

$WeightsDir = Join-Path $RepoRoot "weights"
New-Item -ItemType Directory -Force -Path $WeightsDir | Out-Null
$LocalWeights = Join-Path $WeightsDir "yolov8m.pt"
$SiblingWeights = Join-Path (Split-Path -Parent $RepoRoot) "CCTV_keyframes_retrieving\outputs\model-cache\yolo\yolov8m.pt"

if (-not (Test-Path $LocalWeights)) {
    if (Test-Path $SiblingWeights) {
        Write-Host "==> Copying yolov8m.pt weights from local cache..." -ForegroundColor Green
        Copy-Item $SiblingWeights $LocalWeights
    } else {
        Write-Host "==> Downloading yolov8m.pt weights..." -ForegroundColor Cyan
        & $VenvPython -c "from ultralytics import YOLO; YOLO(r'$LocalWeights')"
    }
}

Write-Host "==> Setup complete! Run .\scripts\Start-App.ps1 or double-click Open-TrafficDemo.cmd to launch." -ForegroundColor Green
