param(
    [switch]$CpuOnly,
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

Write-Host "==> Tạo môi trường ảo .venv tại $RepoRoot\.venv ..." -ForegroundColor Cyan
& $Python -m venv .venv
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"

& $VenvPython -m pip install --upgrade pip

if ($CpuOnly) {
    Write-Host "==> Cài đặt PyTorch (CPU)..." -ForegroundColor Cyan
    & $VenvPython -m pip install torch torchvision
} else {
    Write-Host "==> Cài đặt PyTorch (CUDA 12.6)..." -ForegroundColor Cyan
    & $VenvPython -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu126
}

Write-Host "==> Cài đặt các thư viện tối giản từ requirements.txt..." -ForegroundColor Cyan
& $VenvPython -m pip install -r (Join-Path $RepoRoot "requirements.txt")

$WeightsDir = Join-Path $RepoRoot "weights"
New-Item -ItemType Directory -Force -Path $WeightsDir | Out-Null
$LocalWeights = Join-Path $WeightsDir "yolov8m.pt"
$SiblingWeights = Join-Path (Split-Path -Parent $RepoRoot) "CCTV_keyframes_retrieving\outputs\model-cache\yolo\yolov8m.pt"

if (-not (Test-Path $LocalWeights)) {
    if (Test-Path $SiblingWeights) {
        Write-Host "==> Sao chép weights yolov8m.pt từ cache cục bộ..." -ForegroundColor Green
        Copy-Item $SiblingWeights $LocalWeights
    } else {
        Write-Host "==> Tải weights yolov8m.pt..." -ForegroundColor Cyan
        & $VenvPython -c "from ultralytics import YOLO; YOLO(r'$LocalWeights')"
    }
}

Write-Host "==> Hoàn tất cài đặt! Chạy .\scripts\Start-App.ps1 hoặc nhấp đúp Open-TrafficDemo.cmd để mở ứng dụng." -ForegroundColor Green
