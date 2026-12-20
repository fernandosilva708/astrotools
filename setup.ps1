# SPDX-License-Identifier: GPL-2.0-only
# Configuração para AstroTools em ambiente Windows / PowerShell
# Executar: .\setup.ps1

$ErrorActionPreference = "Stop"

function Assert-LastExitCode {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Description
    )
    if ($LASTEXITCODE -ne 0) {
        throw "$Description falhou (código de saída $LASTEXITCODE)."
    }
}

Write-Host "--- AstroTools: A iniciar configuração para Windows / PowerShell ---" -ForegroundColor Cyan

# 1. ASTAP para Windows (Automação opcional)
Write-Host "A verificar configuração do ASTAP..." -ForegroundColor Cyan
if (-not (Test-Path "C:\ASTAP")) {
    New-Item -ItemType Directory -Path "C:\ASTAP" | Out-Null
}

if (-not (Test-Path "C:\ASTAP\astap_cli.exe")) {
    Write-Host "A descarregar ASTAP CLI..." -ForegroundColor Yellow
    Invoke-WebRequest -Uri "http://www.hnsky.org/astap_cli_win64.exe" -OutFile "C:\ASTAP\astap_cli.exe"
}

if (-not (Test-Path "C:\ASTAP\d80")) {
    Write-Host "A descarregar e extrair catálogo estelar D80..." -ForegroundColor Yellow
    $zipPath = "C:\ASTAP\d80.zip"
    Invoke-WebRequest -Uri "http://www.hnsky.org/astap_d80_star_database.zip" -OutFile $zipPath
    Expand-Archive -Path $zipPath -DestinationPath "C:\ASTAP\d80" -Force
    Remove-Item $zipPath
}

# 2. Configurar ficheiro de ambiente .env
if (-not (Test-Path ".env")) {
    Write-Host "A criar ficheiro .env a partir de .env.example..." -ForegroundColor Yellow
    Copy-Item ".env.example" ".env"
}

# 3. Preparar ambiente virtual Python (sem remoção destrutiva)
if (-not (Test-Path "venv")) {
    Write-Host "A criar ambiente virtual Python (venv)..." -ForegroundColor Cyan
    python -m venv venv
    Assert-LastExitCode "Criação do ambiente virtual"
} else {
    Write-Host "Ambiente virtual venv já existente detetado." -ForegroundColor Cyan
}

$env:PATH = ".\venv\Scripts;" + $env:PATH

# 4. Atualizar dependências Python
Write-Host "A atualizar pip e dependências..." -ForegroundColor Cyan
python -m pip install --upgrade pip
Assert-LastExitCode "Atualização do pip"
if (Test-Path "requirements.lock") {
    python -m pip install -r requirements.lock
    Assert-LastExitCode "Instalação de requirements.lock"
} elseif (Test-Path "requirements.txt") {
    python -m pip install -r requirements.txt
    Assert-LastExitCode "Instalação de requirements.txt"
}
if (Test-Path "requirements-dev.lock") {
    python -m pip install -r requirements-dev.lock
    Assert-LastExitCode "Instalação de requirements-dev.lock"
} elseif (Test-Path "requirements-dev.txt") {
    python -m pip install -r requirements-dev.txt
    Assert-LastExitCode "Instalação de requirements-dev.txt"
}

# 5. Criar estrutura de directórios e pastas persistentes
Write-Host "A preparar pastas de sistema..." -ForegroundColor Cyan
$dirs = @("uploads/gallery", "uploads/avatars", "instance")
foreach ($dir in $dirs) {
    if (-not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir | Out-Null
    }
}

# 6. Inicializar base de dados SQLite de forma segura
Write-Host "A inicializar base de dados..." -ForegroundColor Cyan
$env:FLASK_APP = "wsgi.py"
python -m flask db upgrade
Assert-LastExitCode "Aplicação das migrações Alembic"
python scripts/init-db.py --seed
Assert-LastExitCode "Inicialização da base de dados"

Write-Host "--- Configuração concluída com sucesso! ---" -ForegroundColor Green
Write-Host "Para iniciar, execute: .\venv\Scripts\Activate.ps1; python run.py" -ForegroundColor White
