# One-time setup on the Windows desktop: makes .venv, installs the CUDA
# requirements and starts server\.env from the example. Safe to run again
# after a git pull, to pick up new requirements.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) {
    Write-Host "Making .venv with Python 3.12..."
    py -3.12 -m venv .venv
}
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements-cuda.txt

.venv\Scripts\python.exe -c "import torch; print('CUDA:', torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else '(no GPU found: check the NVIDIA driver)')"

if (-not (Test-Path server\.env)) {
    Copy-Item server\.env.example server\.env
    Write-Host "`nMade server\.env: put COHERE_API_KEY in it, then run .\run.ps1"
    notepad server\.env
} else {
    Write-Host "`nReady: .\run.ps1"
}
