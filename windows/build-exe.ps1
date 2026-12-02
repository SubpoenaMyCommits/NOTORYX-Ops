# Build NOTORYX-Ops.exe for Windows.
# Usage (from repo root, with the wheel already built):
#   pwsh windows/build-exe.ps1 dist\notoryx_ops-*.whl out\
#
# Requires Python 3.10+ and pip in PATH.
param(
    [Parameter(Mandatory)][string]$WheelPath,
    [Parameter(Mandatory)][string]$OutDir
)
$ErrorActionPreference = "Stop"
$WheelPath = Resolve-Path $WheelPath
$OutDir    = New-Item -ItemType Directory -Force -Path $OutDir | Select-Object -ExpandProperty FullName

Write-Host "Installing wheel: $WheelPath"
pip install $WheelPath pyinstaller --quiet

Write-Host "Running PyInstaller..."
pyinstaller `
    --onefile `
    --console `
    --name "NOTORYX Ops" `
    --hidden-import "uvicorn.logging" `
    --hidden-import "uvicorn.loops" `
    --hidden-import "uvicorn.loops.auto" `
    --hidden-import "uvicorn.loops.asyncio" `
    --hidden-import "uvicorn.protocols" `
    --hidden-import "uvicorn.protocols.http" `
    --hidden-import "uvicorn.protocols.http.auto" `
    --hidden-import "uvicorn.protocols.http.h11_impl" `
    --hidden-import "uvicorn.protocols.websockets" `
    --hidden-import "uvicorn.protocols.websockets.auto" `
    --hidden-import "uvicorn.protocols.websockets.websockets_impl" `
    --hidden-import "uvicorn.lifespan" `
    --hidden-import "uvicorn.lifespan.off" `
    --hidden-import "uvicorn.lifespan.on" `
    --collect-all "notoryx_ops" `
    windows/launcher.py

$VERSION = python -c "import tomllib; print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])"
$ZipName = "notoryx-ops-$VERSION-windows.zip"
Compress-Archive -Path "dist\NOTORYX Ops.exe" -DestinationPath "$OutDir\$ZipName" -Force
Write-Host "Built $OutDir\$ZipName"
