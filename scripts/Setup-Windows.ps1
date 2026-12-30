param(
    [switch]$CpuOnly,
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$Command,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $Command $($Arguments -join ' ')"
    }
}

function Resolve-PythonCommand {
    param(
        [Parameter(Mandatory = $true)][string]$Spec
    )
    $Trimmed = $Spec.Trim()
    if (-not (Test-Path -LiteralPath $Trimmed) -and $Trimmed -match '\s') {
        $Parts = $Trimmed -split '\s+'
        [string[]]$PrefixArgs = if ($Parts.Length -gt 1) { @($Parts[1..($Parts.Length - 1)]) } else { @() }
        return [pscustomobject]@{
            Command    = $Parts[0]
            PrefixArgs = [string[]]$PrefixArgs
        }
    }
    return [pscustomobject]@{
        Command    = $Trimmed
        PrefixArgs = [string[]]@()
    }
}

Write-Host "==> Creating virtual environment .venv at $RepoRoot\.venv ..." -ForegroundColor Cyan
$PythonSpec = Resolve-PythonCommand $Python
Invoke-Checked $PythonSpec.Command (@($PythonSpec.PrefixArgs) + @("-m", "venv", ".venv"))
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"

Invoke-Checked $VenvPython @("-m", "pip", "install", "--upgrade", "pip")

if ($CpuOnly) {
    Write-Host "==> Installing PyTorch (CPU)..." -ForegroundColor Cyan
    Invoke-Checked $VenvPython @("-m", "pip", "install", "torch", "torchvision")
} else {
    Write-Host "==> Installing PyTorch (CUDA 12.6)..." -ForegroundColor Cyan
    Invoke-Checked $VenvPython @("-m", "pip", "install", "torch", "torchvision", "--index-url", "https://download.pytorch.org/whl/cu126")
}

Write-Host "==> Installing minimal dependencies from requirements.txt..." -ForegroundColor Cyan
Invoke-Checked $VenvPython @("-m", "pip", "install", "-r", (Join-Path $RepoRoot "requirements.txt"))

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
        Invoke-Checked $VenvPython @("-c", "import sys; from ultralytics import YOLO; YOLO(sys.argv[1])", $LocalWeights)
    }
}

Write-Host "==> Setup complete! Run .\scripts\Start-App.ps1 or double-click Open-TrafficDemo.cmd to launch." -ForegroundColor Green
