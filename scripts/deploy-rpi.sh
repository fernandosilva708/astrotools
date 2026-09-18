#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail

# Script de validação e implantação (deploy) para Raspberry Pi 5
# Uso: ./scripts/deploy-rpi.sh [utilizador@ip_da_rpi] [caminho_remoto]
# Exemplo: ./scripts/deploy-rpi.sh pi@192.168.1.150 /home/pi/astrotools

RPI_TARGET="${1:-}"
REMOTE_PATH="${2:-/home/pi/astrotools}"

echo "========================================================"
echo "🔭 AstroTools: Validação e Implantação para Raspberry Pi"
echo "========================================================"

# 1. Executar validações prévias de qualidade no ambiente local
echo "🔍 [1/4] A executar verificação de estilo e linter (ruff)..."
ruff check .

echo "📐 [2/4] A verificar formatação de código (ruff format)..."
ruff format --check .

echo "🏷️  [3/4] A validar integridade de tipos estáticos (pyrefly)..."
pyrefly check

echo "🧪 [4/4] A executar suite de testes de regressão (pytest)..."
pytest -q

echo "✅ Todas as validações locais foram superadas com sucesso!"

if [ -z "$RPI_TARGET" ]; then
    echo ""
    echo "ℹ️  Nenhum destino remoto fornecido. Validação concluída localmente."
    echo "Para implantar na Raspberry Pi 5, execute:"
    echo "  ./scripts/deploy-rpi.sh pi@<IP_DA_RASPBERRY_PI> [caminho_remoto]"
    exit 0
fi

echo ""
echo "📦 A iniciar sincronização segura de código com $RPI_TARGET:$REMOTE_PATH..."

# Sincronização segura excluindo estritamente ficheiros de dados persistentes e segredos
rsync -avz --progress \
    --exclude '.git/' \
    --exclude '.env' \
    --exclude 'venv/' \
    --exclude '.venv/' \
    --exclude 'instance/' \
    --exclude 'uploads/' \
    --exclude '__pycache__/' \
    --exclude '*.pyc' \
    --exclude '.pytest_cache/' \
    --exclude '*.db' \
    --exclude '*.bak' \
    --exclude 'scratch/' \
    --exclude '.DS_Store' \
    --exclude 'Thumbs.db' \
    ./ "$RPI_TARGET:$REMOTE_PATH/"

echo ""
echo "🚀 Código sincronizado com sucesso!"
echo "Para reiniciar o serviço na Raspberry Pi 5 via SSH:"
echo "  ssh $RPI_TARGET 'sudo systemctl restart astrotools.service'"
echo "Para verificar os registos:"
echo "  ssh $RPI_TARGET 'journalctl -u astrotools.service -f -n 50'"
