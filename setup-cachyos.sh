#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# ═══════════════════════════════════════════════════════════════
# AstroTools — Script de Instalação para CachyOS (Arch Linux)
# ═══════════════════════════════════════════════════════════════
#
# Este script configura um ambiente completo de desenvolvimento ou
# produção do AstroTools no CachyOS.
#
# Utilização:
#   chmod +x setup-cachyos.sh
#   ./setup-cachyos.sh                    # modo interativo
#   ./setup-cachyos.sh --production       # modo produção (sem prompt)
#   ./setup-cachyos.sh --dev              # modo desenvolvimento
#
# SPDX-License-Identifier: GPL-2.0-only

set -euo pipefail

# ── Cores para saída terminal ─────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

info()    { echo -e "${BLUE}[INFO]${NC}    $*"; }
success() { echo -e "${GREEN}[OK]${NC}      $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC}    $*"; }
error()   { echo -e "${RED}[ERROR]${NC}  $*"; }

# ── Modos de instalação ───────────────────────────────────────
MODE=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --production) MODE="production"; shift ;;
        --dev)        MODE="development"; shift ;;
        --help|-h)
            echo "Utilização: $0 [--production|--dev|--help]"
            exit 0
            ;;
        *) error "Opção desconhecida: $1"; exit 1 ;;
    esac
done

# ── Verificar permissões root ─────────────────────────────────
if [[ $EUID -eq 0 ]]; then
    error "Este script NÃO deve ser executado como root."
    error "Execute sem sudo; o venv e o projecto correm no utilizador normal."
    exit 1
fi

# ── Verificar que estamos no Arch/CachyOS ─────────────────────
if ! command -v pacman &>/dev/null; then
    error "pacman não encontrado. Este script destina-se a distribuições Arch Linux (CachyOS)."
    exit 1
fi

# ═══════════════════════════════════════════════════════════════
# FASE 1 — Depências do sistema via pacman
# ═══════════════════════════════════════════════════════════════
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
info "FASE 1 — A instalar dependências do sistema..."
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

# Atualizar os repositórios
info "A atualizar os repositórios pacman..."
sudo pacman -Sy --noconfirm

# Instalar pacotes base necessários
info "A instalar pacotes base (python, build tools, etc.)..."
sudo pacman -S --noconfirm \
    python \
    python-virtualenv \
    python-pip \
    python-wheel \
    gcc \
    make \
    libffi \
    openssl \
    openssl-1.1 \
    rsync \
    rclone \
    git \
    imagemagick \
    astropy

# Verificar se o Python 3.11+ está disponível
PYTHON_BIN=""
for candidate in python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" &>/dev/null; then
        PYTHON_BIN="$candidate"
        break
    fi
done

if [[ -z "$PYTHON_BIN" ]]; then
    error "Python 3.11+ não encontrado. Instale com:"
    error "  sudo pacman -S python"
    exit 1
fi

info "Python detetado: $($PYTHON_BIN --version 2>&1)"

# Verificar se o astap-cli está disponível (opcional, para plate solving local)
if pacman -Qs astap-cli &>/dev/null || pacman -Qs astap &>/dev/null; then
    info "astap-cli detetado no sistema (plate solving local disponível)."
else
    warn "astap-cli não detetado. O plate solving local (ASTAP) ficará indisponível."
    warn "Instale com: sudo pacman -S astap-cli  (se disponível no AUR)"
    warn "Ou configure ASTROMETRY_URL para a API online Astrometry.net."
fi

# ═══════════════════════════════════════════════════════════════
# FASE 2 — Clonar o repositório (se ainda não existe)
# ═══════════════════════════════════════════════════════════════
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
info "FASE 2 — A preparar o diretório do projeto..."
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

PROJECT_DIR="${HOME}/astrotools"

if [[ -d "$PROJECT_DIR/.git" ]]; then
    info "Repositório já existe em $PROJECT_DIR"
    cd "$PROJECT_DIR"
else
    info "A clonar o repositório..."
    git clone https://github.com/fernandosilva708/astrotools.git "$PROJECT_DIR"
    cd "$PROJECT_DIR"
    success "Repositório clonado em $PROJECT_DIR"
fi

# ═══════════════════════════════════════════════════════════════
# FASE 3 — Criar e ativar o ambiente virtual
# ═══════════════════════════════════════════════════════════════
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
info "FASE 3 — A configurar o ambiente virtual..."
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

if [[ ! -d "venv" ]]; then
    info "A criar o ambiente virtual com $PYTHON_BIN..."
    $PYTHON_BIN -m venv venv
    success "Ambiente virtual criado em $(pwd)/venv"
else
    info "Ambiente virtual já existe em $(pwd)/venv"
fi

# Ativar o venv
source venv/bin/activate

# Atualizar pip, setuptools e wheel
info "A atualizar pip, setuptools e wheel..."
pip install --upgrade pip setuptools wheel

# ═══════════════════════════════════════════════════════════════
# FASE 4 — Instalar dependências Python
# ═══════════════════════════════════════════════════════════════
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
info "FASE 4 — A instalar dependências Python..."
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

# Tentar instalar com os lockfiles (recomendado — versões fixas com hashes)
if [[ -f "requirements.lock" ]]; then
    info "A instalar a partir de requirements.lock (versões fixas + hashes)..."
    pip install -r requirements.lock
    success "Dependências de runtime instaladas a partir de requirements.lock"
elif [[ -f "requirements.txt" ]]; then
    info "A instalar a partir de requirements.txt..."
    pip install -r requirements.txt
    success "Dependências de runtime instaladas a partir de requirements.txt"
else
    error "Nenhum ficheiro de requisitos encontrado (requirements.txt ou requirements.lock)."
    exit 1
fi

# Instalar ferramentas de desenvolvimento (opcional)
if [[ -f "requirements-dev.lock" ]]; then
    info "A instalar ferramentas de desenvolvimento (ruff, pytest, etc.)..."
    pip install -r requirements-dev.lock
    success "Ferramentas de desenvolvimento instaladas"
elif [[ -f "requirements-dev.txt" ]]; then
    info "A instalar ferramentas de desenvolvimento (ruff, pytest, etc.)..."
    pip install -r requirements-dev.txt
    success "Ferramentas de desenvolvimento instaladas"
else
    warn "Nenhum ficheiro de requisitos de desenvolvimento encontrado."
    warn "Instale manualmente: pip install ruff pytest"
fi

# ═══════════════════════════════════════════════════════════════
# FASE 5 — Configurar variáveis de ambiente (.env)
# ═══════════════════════════════════════════════════════════════
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
info "FASE 5 — A configurar o ficheiro .env..."
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

if [[ -f ".env" ]]; then
    warn "Ficheiro .env já existe. Ser-lhe-á apresentada a configuração atual."
    info "Cópia de segurança: .env.bak criada."
    cp .env ".env.bak.$(date +%Y%m%d_%H%M%S)"
fi

if [[ -f ".env.example" ]]; then
    cp .env.example .env
    info "Ficheiro .env criado a partir de .env.example"
else
    error "Ficheiro .env.example não encontrado. Crie manualmente o .env."
    exit 1
fi

# Ajustar o .env com base no modo selecionado
if [[ "$MODE" == "production" ]]; then
    # Modo produção — interativo ou com geração de chave
    if [[ -z "${ADMIN_USERNAME:-}" ]] || [[ -z "${ADMIN_PASSWORD:-}" ]]; then
        info "Modo produção: será pedido para definir uma SECRET_KEY e credenciais de admin."
    fi
    # Gerar uma SECRET_KEY segura se ainda for o valor padrão
    if grep -q "altere-esta-chave-em-producao\|chave-secreta-padrao" .env 2>/dev/null; then
        NEW_SECRET=$(python3 -c "import secrets; print(secrets.token_urlsafe(64))")
        sed -i "s|SECRET_KEY=.*|SECRET_KEY=${NEW_SECRET}|" .env
        success "SECRET_KEY segura gerada automaticamente."
    fi
    sed -i 's|APP_ENV=.*|APP_ENV=production|' .env
    sed -i 's|HOST=.*|HOST=0.0.0.0|' .env
elif [[ "$MODE" == "development" ]]; then
    sed -i 's|APP_ENV=.*|APP_ENV=development|' .env
    sed -i 's|DEBUG=.*|DEBUG=1|' .env || true
fi

# Prompt interativo para editar o .env
if [[ -z "$MODE" ]]; then
    echo ""
    info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    info "FASE 5 (continuação) — Configure o ficheiro .env"
    info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo ""
    info "O ficheiro .env foi criado a partir de .env.example"
    echo ""

    # Perguntar sobre modo
    echo "Selecione o modo de instalação:"
    echo "  1) Desenvolvimento (local, DEBUG activado)"
    echo "  2) Produção (rede local, DEBUG desativado, SECRET_KEY segura)"
    echo "  3) Avançar sem alterações (editar manualmente depois)"
    read -rp "Opção [1]: " mode_choice
    mode_choice="${mode_choice:-1}"

    case "$mode_choice" in
        1)
            sed -i 's|APP_ENV=.*|APP_ENV=development|' .env
            sed -i 's|HOST=.*|HOST=127.0.0.1|' .env
            info "Modo desenvolvimento selecionado."
            ;;
        2)
            NEW_SECRET=$(python3 -c "import secrets; print(secrets.token_urlsafe(64))")
            sed -i "s|SECRET_KEY=.*|SECRET_KEY=${NEW_SECRET}|" .env
            sed -i 's|APP_ENV=.*|APP_ENV=production|' .env
            sed -i 's|HOST=.*|HOST=0.0.0.0|' .env
            info "Modo produção selecionado. SECRET_KEY segura gerada."

            # Pedir credenciais do administrador
            read -rp "Username do administrador [admin]: " admin_user
            read -s -rp "Palavra-passe do administrador: " admin_pass
            echo ""
            read -rp "Email do administrador [${admin_user:-admin}@localhost]: " admin_email
            admin_user="${admin_user:-admin}"
            admin_email="${admin_email:-${admin_user:-admin}@localhost}"

            # Atualizar .env com as credenciais (descomentar)
            sed -i 's|^#\?ADMIN_USERNAME=.*|ADMIN_USERNAME='"${admin_user}"'|' .env
            sed -i "s|^#\?ADMIN_PASSWORD=.*|ADMIN_PASSWORD='${admin_pass}'|" .env
            sed -i 's|^#\?ADMIN_EMAIL=.*|ADMIN_EMAIL='"${admin_email}"'|' .env
            success "Credenciais do administrador definidas no .env"
            ;;
        3)
            info "A avançar. Pode editar o .env manualmente depois."
            ;;
        *)
            warn "Opção inválida. A avançar com a configuração padrão."
            ;;
    esac

    # Abrir editor para o .env
    read -rp "Deseja editar o .env agora? [s/N]: " edit_env
    if [[ "${edit_env,,}" == "s" || "${edit_env,,}" == "sim" || "${edit_env,,}" == "y" || "${edit_env,,}" == "sim" ]]; then
        if command -v nano &>/dev/null; then
            editor="nano"
        elif command -v vim &>/dev/null; then
            editor="vim"
        elif command -v vi &>/dev/null; then
            editor="vi"
        elif command -v code &>/dev/null; then
            editor="code --wait"
        else
            editor="nano"
            warn "Nenhum editor comum encontrado. A tentar nano."
        fi
        $editor .env
    fi
fi

# ═══════════════════════════════════════════════════════════════
# FASE 6 — Inicializar a base de dados
# ═══════════════════════════════════════════════════════════════
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
info "FASE 6 — A inicializar a base de dados SQLite..."
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

# Criar diretório de instância se necessário
mkdir -p instance

# Aplicar migrações Alembic
info "A aplicar migrações Alembic..."
export FLASK_APP=wsgi
flask db upgrade
success "Migrações aplicadas com sucesso."

# Carregar catálogo base e criar administrador
info "A carregar o catálogo base de dados (objetos celestes e localizações)..."
export PYTHONPATH="${PYTHONPATH}:${PWD}"
python seed_db.py
success "Catálogo base carregado."

# Verificar se o administrador foi criado
if [[ -n "${ADMIN_USERNAME:-}" ]] || grep -q "^ADMIN_USERNAME=" .env 2>/dev/null; then
    if grep -q "^ADMIN_USERNAME=" .env 2>/dev/null; then
        info "O administrador foi criado a partir do .env."
        info "Verifique o .env para os detalhes. Remova ADMIN_USERNAME, ADMIN_PASSWORD e ADMIN_EMAIL do .env após a primeira utilização por motivos de segurança."
    fi
else
    warn "Nenhum administrador criado (ADMIN_USERNAME/ADMIN_PASSWORD não definidos)."
    echo ""
    info "Para criar o administrador manualmente, execute:"
    echo ""
    echo "  ADMIN_USERNAME='seu_username' \\"
    echo "  ADMIN_PASSWORD='sua-senha-forte-com-8-caracteres-minimo' \\"
    echo "  ADMIN_EMAIL='seu@email.com' \\"
    echo "  python seed_db.py"
    echo ""
fi

# ═══════════════════════════════════════════════════════════════
# FASE 7 — Pré-descarregar o kernel de efemérides (opcional)
# ═══════════════════════════════════════════════════════════════
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
info "FASE 7 — Kernel de efemérides (Opcional)"
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

# Em modo não interativo (--production/--dev) ou sem terminal, não há prompt:
# o kernel é descarregado por defeito (com falha tolerada, sem abortar o setup).
# Nota: a aplicação NÃO faz download implícito do kernel; se ficar em falta as
# rotas de efemérides devolvem HTTP 503 até o instalar manualmente.
if [[ -z "$MODE" && -t 0 ]]; then
    read -rp "Deseja descarregar o kernel de efemérides DE440 (~64 MB)? [S/n]: " download_kernel
    download_kernel="${download_kernel:-s}"
else
    info "Modo não interativo: a descarregar o kernel DE440 por defeito..."
    download_kernel="s"
fi

if [[ "${download_kernel,,}" == "s" || "${download_kernel,,}" == "sim" || "${download_kernel,,}" == "y" ]]; then
    info "A descarregar o kernel de efemérides JPL DE440..."
    if python scripts/download_ephemeris.py; then
        success "Kernel descarregado em instance/ephem_data/de440.bsp"
    else
        warn "Falha ao descarregar o kernel DE440 (sem rede?)."
        warn "As efemérides ficarão indisponíveis até executar:"
        warn "  python scripts/download_ephemeris.py"
    fi
else
    warn "Kernel DE440 não instalado. As rotas de efemérides devolvem HTTP 503"
    warn "até executar manualmente: python scripts/download_ephemeris.py"
fi

# ═══════════════════════════════════════════════════════════════
# FASE 8 — Configuração ASTAP (opcional)
# ═══════════════════════════════════════════════════════════════
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
info "FASE 8 — ASTAP (Plate Solving Local) — Opcional"
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

if command -v astap_cli &>/dev/null; then
    sed -i 's|ASTAP_CLI_PATH=.*|ASTAP_CLI_PATH=/usr/bin/astap_cli|' .env
    info "ASTAP_CLI_PATH configurado para /usr/bin/astap_cli no .env"
else
    warn "astap_cli não encontrado no PATH."
    echo ""
    info "Para plate solving local, instale o ASTAP:"
    echo ""
    echo "  1. Descarregue de: https://www.astapuniverse.com/"
    echo "  2. Instale: sudo tar -xzf astap*.tar.gz -C /"
    echo "  3. Configure ASTAP_CLI_PATH e ASTAP_CATALOG_PATH no .env"
    echo ""
fi

# ═══════════════════════════════════════════════════════════════
# FASE 9 — Testes e validação
# ═══════════════════════════════════════════════════════════════
if command -v ruff &>/dev/null && command -v pytest &>/dev/null; then
    info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    info "FASE 9 — A executar validações..."
    info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

    info "A executar ruff check..."
    ruff check .
    success "ruff check passou."

    info "A executar ruff format --check..."
    ruff format --check .
    success "ruff format passou."

    info "A executar a suite de testes..."
    pytest -q
    success "Todos os testes passaram!"
else
    warn "ruff ou pytest não encontrados. A validar não será possível."
    warn "Instale para garantir a qualidade do código."
fi

# ═══════════════════════════════════════════════════════════════
# FASE 10 — Resumo final
# ═══════════════════════════════════════════════════════════════
echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║                                                          ║"
echo "║          AstroTools — Instalação Concluída! 🚀           ║"
echo "║                                                          ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""
info "Projeto instalado em: ${PROJECT_DIR}"
info "Ambiente virtual:     ${PROJECT_DIR}/venv"
info "Ficheiro de config:   ${PROJECT_DIR}/.env"
info "Base de dados:        ${PROJECT_DIR}/instance/astrotools.db"
echo ""

# Detectar o modo ativo
APP_ENV=$(grep "^APP_ENV=" .env 2>/dev/null | cut -d= -f2 || echo "development")
if [[ "$APP_ENV" == "production" ]]; then
    info "Modo: PRODUÇÃO"
    echo ""
    info "Para arrancar em produção, utilize Gunicorn:"
    echo ""
    echo "  # No diretório do projeto:"
    echo "  source venv/bin/activate"
    echo "  gunicorn -c gunicorn_config.py wsgi:app"
    echo ""
    info "Ou configure o serviço systemd:"
    echo ""
    echo "  sudo cp systemd/astrotools.service /etc/systemd/system/astrotools.service"
    echo "  sudo sed -i 's|User=pi|User='"$(whoami)"'|' /etc/systemd/system/astrotools.service"
    echo "  sudo sed -i 's|Group=pi|Group='"$(whoami)"'|' /etc/systemd/system/astrotools.service"
    echo "  sudo sed -i 's|/home/pi/astrotools|${PROJECT_DIR}|g' /etc/systemd/system/astrotools.service"
    echo "  sudo sed -i 's|/home/pi/astrotools/venv|${PROJECT_DIR}/venv|' /etc/systemd/system/astrotools.service"
    echo "  sudo systemctl daemon-reload"
    echo "  sudo systemctl enable --now astrotools.service"
    echo ""
    echo "  Aceda em: http://<SEU_IP>:5000"
else
    info "Modo: DESENVOLVIMENTO"
    echo ""
    info "Para arrancar em modo desenvolvimento:"
    echo ""
    echo "  cd ${PROJECT_DIR}"
    echo "  source venv/bin/activate"
    echo "  python run.py"
    echo ""
    echo "  Aceda em: http://127.0.0.1:5000"
fi

echo ""
info "Documentação: consulte os ficheiros docs/*.md"
info "Testes:       pytest -q"
info "Lint:         ruff check .  e  ruff format --check ."
echo ""
success "Instalação concluída com sucesso!"
