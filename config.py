# SPDX-License-Identifier: GPL-2.0-only
"""Módulo de configuração centralizada da aplicação AstroTools.

Suporta múltiplos ambientes (desenvolvimento, testes e produção) com valores
por defeito seguros e leitura de variáveis de ambiente.
"""

import os
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import load_dotenv

# Directório base da aplicação (raiz do projecto)
BASE_DIR = Path(__file__).resolve().parent

# Carrega o .env antes de avaliar as variáveis usadas nas classes de configuração
load_dotenv(BASE_DIR / ".env")


def get_database_uri(database_path=None, database_url=None, base_dir=BASE_DIR):
    """Calcula o URI do SQLAlchemy para SQLite de forma segura e agnóstica de SO."""
    if database_url:
        return database_url

    path_str = database_path or os.getenv("DATABASE_PATH")
    if not path_str:
        # Predefinição: ficheiro instance/astrotools.db relativo à raiz do projecto
        db_file = base_dir / "instance" / "astrotools.db"
    else:
        p = Path(path_str)
        db_file = p if p.is_absolute() else base_dir / p

    # Assegura que o directório pai da base de dados existe
    db_file.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{db_file.as_posix()}"


class Config:
    """Configuração base comum a todos os ambientes."""

    # Chave secreta da aplicação
    SECRET_KEY = os.getenv("SECRET_KEY", "chave-secreta-padrao-desenvolvimento")

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)

    @classmethod
    def validate(cls):
        """Validações obrigatórias de ambiente para todas as configurações."""
        insecure_keys = {
            "chave-secreta-padrao-desenvolvimento",
            "dev-secret-key",
            "change-me-in-production",
            "altere-esta-chave-em-producao",
            "",
            None,
        }
        if cls.SECRET_KEY in insecure_keys:
            raise ValueError(
                "A variável de ambiente SECRET_KEY deve ser definida com um valor aleatório "
                "e seguro. Gere uma com: python -c "
                '"import secrets; print(secrets.token_hex(32))"'
            )

    # Base de dados SQLite
    SQLALCHEMY_DATABASE_URI = get_database_uri(
        database_path=os.getenv("DATABASE_PATH"),
        database_url=os.getenv("DATABASE_URL"),
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Pastas de dados e carregamento de imagens
    GALLERY_UPLOAD_FOLDER = os.getenv(
        "GALLERY_UPLOAD_FOLDER", str(BASE_DIR / "uploads" / "gallery")
    )
    SEESTAR_IMPORT_PATH = os.getenv("SEESTAR_IMPORT_PATH", "")
    # Importação WiFi do Seestar S50: endereço do telescópio (IPv4/IPv6) e
    # caminho da chave privada PEM usada no handshake JSON-RPC (porta 4700).
    SEESTAR_HOST = os.getenv("SEESTAR_HOST", "")
    SEESTAR_KEY_PATH = os.getenv("SEESTAR_KEY_PATH", "")

    # Astrometria e resolução de coordenadas
    ASTROMETRY_API_KEY = os.getenv("ASTROMETRY_API_KEY", "")
    ASTROMETRY_URL = os.getenv("ASTROMETRY_URL", "https://nova.astrometry.net/api/")

    # Proxy Telescopius
    TELESCOPIUS_BASE_URL = os.getenv("TELESCOPIUS_BASE_URL", "https://telescopius.com")

    # Cópia de segurança remota (rclone)
    RCLONE_REMOTE = os.getenv("RCLONE_REMOTE", "")
    RCLONE_PATH = os.getenv("RCLONE_PATH", "")

    # Guardião de espaço livre local (I4): a Fase A recusa importar com
    # menos de BACKUP_MIN_FREE_GB disponíveis no disco da galeria.
    BACKUP_MIN_FREE_GB = float(os.getenv("BACKUP_MIN_FREE_GB", "5.0"))

    # Resolução astrométrica local ASTAP
    ASTAP_CLI_PATH = os.getenv("ASTAP_CLI_PATH", "/usr/bin/astap_cli")
    ASTAP_CATALOG_PATH = os.getenv("ASTAP_CATALOG_PATH", "/opt/astap/d80")

    # Endurecimento de headers de segurança HTTP (configurável por ambiente)
    # Nota: 'unsafe-inline' foi removido de script-src na R2-2/R2-3 (23/12/2026):
    # os templates já não têm handlers inline nem blocos <script>/<style>
    # internos (guarda de regressão em tests/test_no_inline_handlers.py).
    # Na R2-4 (24/12/2026) foi removido também de style-src: todos os atributos
    # style="..." foram migrados para classes CSS dedicadas em
    # app/static/css/pico.custom.css (guarda de regressão em
    # tests/test_no_inline_handlers.py e tests/test_security_headers.py).
    # O tema escuro (R2-8) NÃO requer relaxamento: o theme.js apenas define o
    # atributo data-theme via setAttribute (não é conteúdo inline) e a folha
    # usa seletores de atributo simples num ficheiro externo.
    # Chart.js 4.5.0 é servido localmente em app/static/js/vendor/ (sem CDN),
    # permitindo que os gráficos funcionem offline na Raspberry Pi e mantendo
    # script-src restrito a 'self'.
    CONTENT_SECURITY_POLICY = os.getenv(
        "CONTENT_SECURITY_POLICY",
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "font-src 'self'; "
        "object-src 'none'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'",
    )
    PERMISSIONS_POLICY = os.getenv(
        "PERMISSIONS_POLICY",
        "camera=(), microphone=(), geolocation=(), payment=(), usb=(), serial=(), "
        "browsing-topics=(), interest-cohort=()",
    )

    # Configurações de rede e registo (logging)
    HOST = os.getenv("HOST", "127.0.0.1")
    PORT = int(os.getenv("PORT", "5000"))
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    LOG_FORMAT = os.getenv("LOG_FORMAT", "text")
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_CONTENT_LENGTH", str(32 * 1024 * 1024)))

    # Limites de tentativas por janela deslizante no início de sessão e registo
    # (aplicados em app/auth/routes.py; o limite global de login é 3× este valor).
    AUTH_RATE_LIMIT_LOGIN = int(os.getenv("AUTH_RATE_LIMIT_LOGIN", "10"))
    AUTH_RATE_LIMIT_REGISTER = int(os.getenv("AUTH_RATE_LIMIT_REGISTER", "10"))
    AUTH_RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("AUTH_RATE_LIMIT_WINDOW_SECONDS", "300"))

    # Plate solving automático após ingestão/upload de imagens (predefinição: ligado).
    AUTO_SOLVE_AFTER_INGEST = os.getenv("AUTO_SOLVE_AFTER_INGEST", "1") == "1"
    # R2-5 (24/12/2026): limite de solves ASTAP concorrentes no pool automático.
    # A abordagem anterior (uma thread por imagem) bloqueou o Raspberry Pi numa
    # importação de 1000 imagens; 2 é um valor seguro para um Pi 4/5.
    AUTO_SOLVE_MAX_WORKERS = int(os.getenv("AUTO_SOLVE_MAX_WORKERS", "2"))

    # R4-3 (24/12/2026): criação automática de registos de observação a partir
    # dos metadados da galeria após o plate solving (predefinição: ligado).
    # A deduplicação agrupa imagens do mesmo alvo capturadas dentro da janela
    # ``AUTO_OBSERVATION_DEDUP_HOURS`` (predefinição: 6 horas) numa única
    # observação; o CLI scripts/auto-observations.py retroactiva o histórico.
    AUTO_OBSERVATIONS = os.getenv("AUTO_OBSERVATIONS", "1") == "1"
    AUTO_OBSERVATION_DEDUP_HOURS = int(os.getenv("AUTO_OBSERVATION_DEDUP_HOURS", "6"))

    # Alerta de céu limpo (R1-7): script scripts/clean-sky-alert.py via timer systemd.
    # Desactivado por defeito; exige um canal de notificação (ntfy.sh ou SMTP).
    CLEAN_SKY_ALERT_ENABLED = os.getenv("CLEAN_SKY_ALERT_ENABLED", "0") == "1"
    CLEAN_SKY_CLOUD_THRESHOLD = int(os.getenv("CLEAN_SKY_CLOUD_THRESHOLD", "25"))
    NTFY_TOPIC = os.getenv("NTFY_TOPIC", "")
    NTFY_BASE_URL = os.getenv("NTFY_BASE_URL", "https://ntfy.sh")
    SMTP_HOST = os.getenv("SMTP_HOST", "")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_START_TLS = os.getenv("SMTP_START_TLS", "1")
    ALERT_EMAIL_FROM = os.getenv("ALERT_EMAIL_FROM", "")
    ALERT_EMAIL_TO = os.getenv("ALERT_EMAIL_TO", "")

    ENVIRONMENT = "development"
    DEBUG = False
    TESTING = False


class DevelopmentConfig(Config):
    """Configuração destinada ao ambiente de desenvolvimento local (PC / WSL)."""

    DEBUG = True
    # Em desenvolvimento local, o host predefinido é 127.0.0.1
    HOST = os.getenv("HOST", "127.0.0.1")


class TestingConfig(Config):
    """Configuração destinada à execução da suite de testes automatizados."""

    ENVIRONMENT = "testing"
    TESTING = True
    DEBUG = True
    WTF_CSRF_ENABLED = False
    # Base de dados em memória para isolamento total dos testes
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"


def is_valid_fernet_key(value: str | None) -> bool:
    """Indica se ``value`` é uma chave Fernet válida (base64 urlsafe de 32 bytes)."""
    if not value:
        return False
    try:
        Fernet(value.encode())
        return True
    except (ValueError, TypeError):
        return False


class ProductionConfig(Config):
    """Configuração destinada à execução em produção (Raspberry Pi 5 / Servidor)."""

    ENVIRONMENT = "production"
    DEBUG = False
    TESTING = False
    # Em produção na rede local, permite escutar em todas as interfaces se configurado
    HOST = os.getenv("HOST", "0.0.0.0")

    @classmethod
    def init_app(cls, app):
        """Validações estritas de segurança para o ambiente de produção."""
        # Cookies de sessão apenas via HTTPS por defeito; SESSION_COOKIE_SECURE=0
        # permite opt-out explícito em instalações LAN servidas só por HTTP.
        app.config["SESSION_COOKIE_SECURE"] = os.getenv("SESSION_COOKIE_SECURE", "1") == "1"

        secret = app.config.get("SECRET_KEY")
        chaves_inseguras = {
            "chave-secreta-padrao-desenvolvimento",
            "dev-secret-key",
            "change-me-in-production",
            "altere-esta-chave-em-producao",
            "",
            None,
        }
        if secret in chaves_inseguras:
            raise ValueError(
                "ERRO DE SEGURANÇA: É obrigatório definir uma variável de ambiente SECRET_KEY "
                "segura e não predefinida para executar em ambiente de produção."
            )
        if not secret or len(secret) < 32:
            raise ValueError(
                "ERRO DE SEGURANÇA: SECRET_KEY em produção deve ter pelo menos 32 "
                "caracteres aleatórios. Gere uma com: python -c "
                '"import secrets; print(secrets.token_hex(32))"'
            )

        # A encriptação de campos sensíveis (ex.: astrometry_api_key) não pode
        # depender silentemente de SECRET_KEY em produção. Exige-se FERNET_KEY
        # válida; ALLOW_FERNET_FALLBACK=1 documenta uma migração legada explícita.
        fernet_key = os.getenv("FERNET_KEY", "")
        if not is_valid_fernet_key(fernet_key):
            if os.getenv("ALLOW_FERNET_FALLBACK", "0") != "1":
                raise ValueError(
                    "ERRO DE SEGURANÇA: FERNET_KEY válida é obrigatória em produção. "
                    "Gere uma com: python -c "
                    '"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
                )
            import logging

            logging.getLogger(__name__).warning(
                "ALLOW_FERNET_FALLBACK=1: a derivar a chave Fernet de SECRET_KEY "
                "(modo legado; migre os campos cifrados para FERNET_KEY)."
            )


# Dicionário mapeador de ambientes para seleção na Application Factory
config_by_name = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
    "default": DevelopmentConfig,
}
