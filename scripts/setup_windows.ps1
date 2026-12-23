[CmdletBinding()]
param([switch]$LocalAppData, [string]$Python = 'python')
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
& $Python -c "import struct,sys; assert sys.version_info >= (3,10) and struct.calcsize('P') == 8, 'Se requiere Python 3.10+ de 64 bits'"
if ($LASTEXITCODE -ne 0) { throw 'Python incompatible' }
$homePath = Join-Path $env:LOCALAPPDATA 'consensus_hybrid_bot'
$venv = Join-Path (Get-Location) '.venv'
if (-not $LocalAppData) {
    if (-not (Test-Path -LiteralPath "$venv\Scripts\python.exe")) {
        & $Python -m venv $venv
        if ($LASTEXITCODE -ne 0) {
            Write-Warning 'No se pudo crear .venv local. Usando LocalAppData.'
            $LocalAppData = $true
        }
    }
}
if ($LocalAppData) {
    $env:BOT_HOME = $homePath
    $venv = Join-Path $homePath '.venv'
    if (-not (Test-Path -LiteralPath "$venv\Scripts\python.exe")) {
        & $Python -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw 'Error al crear el entorno' }
    }
}
$exe = Join-Path $venv 'Scripts\python.exe'
& $exe -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Fallo al instalar dependencias' }
& $exe -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Dependencias incompatibles' }
& $exe -c "import MetaTrader5, streamlit; from src.config import load; from src.storage.db import connect; print(load(True).path); connect(':memory:').close()"
if ($LASTEXITCODE -ne 0) { throw 'Entorno incompleto' }
& $exe -m pytest -q -p no:cacheprovider
if ($LASTEXITCODE -ne 0) { throw 'Revisar pruebas antes de iniciar' }
Write-Output "Python del proyecto en $exe"
Write-Output 'Configura config/.env antes de conectar a proveedores.'
