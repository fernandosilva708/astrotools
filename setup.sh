#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail

# AstroTools - Script de preparação de ambiente para Raspberry Pi 5 / WSL Debian
# Executar: chmod +x setup.sh && ./setup.sh

echo "========================================================"
echo "🔭 AstroTools: Preparação de Ambiente (Linux / RPi 5)"
echo "========================================================"

# 1. Instalar dependências do sistema operativo (Debian / Raspberry Pi OS)
echo "📦 [1/6] A verificar e instalar dependências do sistema via APT..."
sudo apt-get update
sudo apt-get install -y \
    python3-venv \
    python3-dev \
    python3-pip \
    build-essential \
    libffi-dev \
    libssl-dev \
    rclone \
    udisks2 \
    libopenjp2-7 \
    libtiff6 \
    libjpeg-dev \
    libopenblas-dev \
    wget \
    unzip \
    rsync

# 1.1 Resolução astrométrica local (ASTAP e catálogo D80)
echo "🌌 [1.1] A verificar ASTAP CLI..."
if ! command -v astap_cli &> /dev/null; then
    sudo apt-get install -y astap-cli || echo "⚠️ Aviso: Pacote astap-cli não disponível via apt no repositório atual."
fi

# Instalação opcional do catálogo D80 se fornecido na pasta local
if [ -d "D80" ]; then
    echo "📁 A configurar catálogo estelar D80 em /opt/astap/d80..."
    sudo mkdir -p /opt/astap/d80
    sudo cp -r D80/* /opt/astap/d80/
fi

# 2. Configurar ficheiro de ambiente .env
echo "⚙️ [2/6] A configurar variáveis de ambiente..."
if [ ! -f .env ]; then
    cp .env.example .env
    echo "✅ Ficheiro .env criado com sucesso a partir de .env.example."
    echo "   Por favor, configure as suas credenciais no ficheiro .env antes de executar em produção."
else
    echo "ℹ️  O ficheiro .env já existe, mantido inalterado."
fi

# 3. Criar ou ativar o ambiente virtual Python (sem apagar dados existentes)
echo "🐍 [3/6] A preparar ambiente virtual Python (venv)..."
if [ ! -d "venv" ]; then
    python3 -m venv venv
    echo "✅ Ambiente virtual venv criado com sucesso."
else
    echo "ℹ️  Ambiente virtual venv existente detetado, mantendo a integridade dos pacotes."
fi

# Activação do venv
source venv/bin/activate

# 4. Instalar dependências Python
echo "📥 [4/6] A instalar dependências Python de produção e desenvolvimento..."
python3 -m pip install --upgrade pip
if [ -f "requirements.lock" ]; then
    python3 -m pip install -r requirements.lock
else
    python3 -m pip install -r requirements.txt
fi
if [ -f "requirements-dev.lock" ]; then
    python3 -m pip install -r requirements-dev.lock
elif [ -f "requirements-dev.txt" ]; then
    python3 -m pip install -r requirements-dev.txt
fi

# 5. Criar directórios persistentes e inicializar base de dados
echo "💾 [5/6] A inicializar pastas e base de dados SQLite..."
mkdir -p uploads/gallery uploads/avatars instance

# Aplica as migrações Alembic (sem fallback silencioso para create_all)
export FLASK_APP=wsgi.py
flask db upgrade

# Carrega o catálogo base; se ADMIN_USERNAME/ADMIN_PASSWORD estiverem definidos
# no ambiente ou no .env, cria também o administrador inicial e as localizações.
python3 scripts/init-db.py --seed

# 6. Pré-descarregar e validar o kernel de efemérides JPL DE440
# O ficheiro é guardado em instance/ephem_data/de440.bsp. Se não houver rede,
# o aviso é apresentado e o kernel pode ser instalado depois com:
#   python3 scripts/download_ephemeris.py
echo "🪐 [6/6] A preparar o kernel de efemérides DE440..."
if python3 scripts/download_ephemeris.py; then
    echo "✅ Kernel DE440 disponível em instance/ephem_data/de440.bsp."
else
    echo "⚠️  Aviso: não foi possível descarregar o kernel DE440 (sem rede?)."
    echo "   As efemérides ficarão indisponíveis até executar:"
    echo "     python3 scripts/download_ephemeris.py"
fi

echo "========================================================"
echo "🎉 Configuração concluída com sucesso!"
echo "========================================================"
echo "Para iniciar em modo de desenvolvimento local:"
echo "  source venv/bin/activate"
echo "  python run.py"
echo ""
echo "Para iniciar com Gunicorn em produção:"
echo "  source venv/bin/activate"
echo "  gunicorn -c gunicorn_config.py wsgi:app"
