# SPDX-License-Identifier: GPL-2.0-only
"""Application Factory principal da aplicação AstroTools."""

import logging
import os
import sqlite3

from dotenv import load_dotenv
from flask import Flask, current_app, has_app_context, jsonify, render_template, request
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from sqlalchemy import event, inspect
from sqlalchemy.engine import Engine

load_dotenv()

from config import config_by_name  # noqa: E402

db = SQLAlchemy()
migrate = Migrate()
login_manager = LoginManager()
csrf = CSRFProtect()

login_manager.login_view = "auth.login"
login_manager.login_message = "Por favor inicie sessão para aceder a esta página."
login_manager.login_message_category = "info"


@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    """Configura pragmas SQLite: integridade referencial, WAL e busy timeout.

    O modo WAL permite leituras concorrentes enquanto escritas estão em curso,
    e o ``busy_timeout`` evita erros "database is locked" em acessos paralelos
    (gunicorn com múltiplos workers + tarefas em segundo plano).
    """
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            # Bases em memória ou sistemas de ficheiros sem suporte a WAL.
            pass
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()


def get_config(key, default=None):
    """Obtém um valor de configuração global a partir da tabela system_settings."""
    if not has_app_context():
        return default
    from app.models import SystemSetting

    try:
        config = SystemSetting.query.filter_by(key=key).first()
        return config.value if config else default
    except Exception:
        return default


def get_runtime_config(key, default=None):
    """Lê a configuração global actual da BD com recurso à configuração da aplicação.

    Esta leitura dinâmica garante que alterações feitas por um worker sejam
    visíveis nos restantes processos sem reiniciar a aplicação.
    """
    fallback = default
    if has_app_context():
        from flask import current_app

        fallback = current_app.config.get(key, default)
    return get_config(key, fallback)


def plate_solve_status_key_filter(status):
    """Filtro Jinja: chave i18n do estado de plate solving.

    Delegação lazy em ``app.astrometry.services.plate_solve_status_key`` (o
    módulo de serviços importa ``app.db``, logo não pode ser importado no
    topo deste ficheiro). Os templates usam a chave em ``data-i18n`` mantendo
    o rótulo PT original como fallback visível.
    """
    from app.astrometry.services import plate_solve_status_key

    return plate_solve_status_key(status)


def format_local_datetime_filter(value, fmt="%Y-%m-%d %H:%M"):
    """Filtro Jinja para apresentar datas UTC no fuso da localização do utilizador."""
    from flask import has_request_context
    from flask_login import current_user

    from app.timezone_utils import (
        DEFAULT_TIMEZONE,
        format_local_datetime,
        get_user_timezone,
        get_zoneinfo,
    )

    if has_request_context() and current_user.is_authenticated:
        tz = get_user_timezone(current_user)
    else:
        tz = get_zoneinfo(DEFAULT_TIMEZONE)
    return format_local_datetime(value, tz, fmt)


class _StructuredFormatter(logging.Formatter):
    """Formatador estruturado com suporte opcional a JSON para journalctl e auditoria."""

    # Ativado por configure_logging quando LOG_FORMAT=json.
    as_json: bool = False

    def format(self, record: logging.LogRecord) -> str:
        if getattr(self, "as_json", False):
            import json
            from datetime import UTC, datetime

            payload = {
                "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
                "level": record.levelname,
                "logger": record.name,
                "module": record.module,
                "message": record.getMessage(),
            }
            if record.exc_info:
                payload["exc"] = self.formatException(record.exc_info)
            return json.dumps(payload, ensure_ascii=False)
        return super().format(record)


def configure_logging(app):
    """Configura o sistema de registo estruturado para consola / journalctl.

    O handler é instalado no *logger raiz* (não apenas no ``app``), para que
    todos os módulos ``app.*`` e bibliotecas de terceiros usem o mesmo
    formato. É idempotente: múltiplas criações de app no mesmo processo
    (testes, reloads) reutilizam o handler marcado em vez de acumularem
    handlers duplicados. O logger da aplicação fica no nível configurado; o
    raiz fica em WARNING para bibliotecas externas não inundarem o journal em
    DEBUG.
    """
    log_level_name = str(app.config.get("LOG_LEVEL", "INFO")).upper()
    log_level = getattr(logging, log_level_name, logging.INFO)
    log_format = str(app.config.get("LOG_FORMAT", "text")).lower()

    formatter = _StructuredFormatter(
        "[%(asctime)s] %(levelname)s em %(name)s (%(module)s): %(message)s"
    )
    formatter.as_json = log_format == "json"

    class _AppOnlyBelowWarning(logging.Filter):
        """Registos da app no nível configurado; terceiros só WARNING+.

        O handler vive no logger raiz para formatar tudo de forma consistente,
        mas o nível do handler fica em NOTSET para não cortar DEBUG da app;
        este filtro reproduz a política "app em LOG_LEVEL, bibliotecas
        externas em WARNING" mesmo para bibliotecas que definem o seu próprio
        nível baixo (ex.: astropy/matplotlib).
        """

        def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
            if record.name == "app" or record.name.startswith("app."):
                return True
            return record.levelno >= logging.WARNING

    root_logger = logging.getLogger()
    handler = next(
        (h for h in root_logger.handlers if getattr(h, "_astrotools_handler", False)),
        None,
    )
    if handler is None:
        handler = logging.StreamHandler()
        handler._astrotools_handler = True  # type: ignore[attr-defined]
        handler.addFilter(_AppOnlyBelowWarning())
        root_logger.addHandler(handler)
    handler.setFormatter(formatter)
    # NOTSET: o filtro e os níveis dos loggers é que decidem; assim o DEBUG
    # da app não é cortado por um nível global do handler.
    handler.setLevel(logging.NOTSET)

    # Registos da aplicação no nível pretendido; terceiros apenas WARNING+.
    logging.getLogger("app").setLevel(log_level)
    app.logger.setLevel(log_level)
    root_logger.setLevel(logging.WARNING)
    # Nota: não criar aqui o logger "astropy" (nem outros que usem classes de
    # logger próprias no import): o astropy regista uma AstropyLogger e falha
    # se o nome já existir como Logger base. O filtro do handler e o nível
    # WARNING do root já filtram a verbosidade dessas bibliotecas.


def register_error_handlers(app):
    """Regista gestores semânticos para erros HTTP comuns (404, 413 e 500).

    Os payloads JSON incluem ``error_key`` para os clientes JS traduzirem a
    mensagem (o campo ``error`` mantém a fallback PT, como nas rotas); os
    pedidos HTML recebem páginas traduzíveis de ``errors/``.
    """

    @app.errorhandler(403)
    def forbidden(e):
        if request.is_json or request.path.startswith("/api"):
            return (
                jsonify(
                    {
                        "error": "Acesso negado",
                        "error_key": "error_403_denied",
                        "code": 403,
                    }
                ),
                403,
            )
        return render_template("errors/403.html"), 403

    @app.errorhandler(404)
    def page_not_found(e):
        if request.is_json or request.path.startswith("/api"):
            return (
                jsonify(
                    {
                        "error": "Recurso não encontrado",
                        "error_key": "error_404_not_found",
                        "code": 404,
                    }
                ),
                404,
            )
        return render_template("errors/404.html"), 404

    @app.errorhandler(413)
    def request_entity_too_large(e):
        message = "O ficheiro enviado excede o tamanho máximo permitido."
        if request.is_json or request.path.startswith("/api"):
            return (
                jsonify({"error": message, "error_key": "error_413_message", "code": 413}),
                413,
            )
        return render_template("errors/413.html"), 413

    @app.errorhandler(500)
    def internal_server_error(e):
        app.logger.error(f"Erro interno de servidor: {e}")
        if request.is_json or request.path.startswith("/api"):
            return (
                jsonify(
                    {
                        "error": "Erro interno de servidor",
                        "error_key": "error_500_internal",
                        "code": 500,
                    }
                ),
                500,
            )
        return render_template("errors/500.html"), 500


def create_app(config_name=None):
    """Application Factory principal da aplicação AstroTools."""
    if config_name is None:
        config_name = os.getenv("APP_ENV", "development")

    config_class = config_by_name.get(config_name, config_by_name["default"])

    app = Flask(__name__)
    app.config.from_object(config_class)

    # Endurecimento dos cookies de sessão (Secure apenas quando relevante, para não
    # quebrar desenvolvimento local sobre HTTP plano).
    app.config.setdefault("SESSION_COOKIE_HTTPONLY", True)
    app.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")
    app.config.setdefault("SESSION_COOKIE_SECURE", os.getenv("SESSION_COOKIE_SECURE", "0") == "1")

    # Reavalia a SECRET_KEY no momento da criação da aplicação, garantindo que
    # alterações de ambiente (incluindo as carregadas do .env) são respeitadas.
    app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", app.config.get("SECRET_KEY"))

    # Executa validações obrigatórias de ambiente (ex: SECRET_KEY segura)
    if hasattr(config_class, "validate"):
        config_class.validate()

    # Executa validações adicionais de ambiente caso definidas
    if hasattr(config_class, "init_app"):
        config_class.init_app(app)

    configure_logging(app)
    app.add_template_filter(format_local_datetime_filter, "localdt")
    app.add_template_filter(plate_solve_status_key_filter, "solve_status_key")
    db.init_app(app)

    # Liga o rate limiter à mesma BD para protecção multi-worker
    from app.security import rate_limiter

    db_uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    rate_limiter.init_app(app, db_uri)

    with app.app_context():
        try:
            inspector = inspect(db.engine)
            # A tabela foi renomeada de app_configs para system_settings
            # (migração e5f6a7b8c9d0); aceita ambos os nomes durante a
            # janela de migração.
            if inspector.has_table("system_settings") or inspector.has_table("app_configs"):
                app.config["GALLERY_UPLOAD_FOLDER"] = get_config(
                    "GALLERY_UPLOAD_FOLDER", app.config.get("GALLERY_UPLOAD_FOLDER")
                )
                app.config["SEESTAR_IMPORT_PATH"] = get_config(
                    "SEESTAR_IMPORT_PATH", app.config.get("SEESTAR_IMPORT_PATH")
                )
                app.config["ASTROMETRY_API_KEY"] = get_config(
                    "ASTROMETRY_API_KEY", app.config.get("ASTROMETRY_API_KEY")
                )
                app.config["ASTROMETRY_URL"] = get_config(
                    "ASTROMETRY_URL", app.config.get("ASTROMETRY_URL")
                )
                app.config["TELESCOPIUS_BASE_URL"] = get_config(
                    "TELESCOPIUS_BASE_URL", app.config.get("TELESCOPIUS_BASE_URL")
                )
                app.config["RCLONE_REMOTE"] = get_config(
                    "RCLONE_REMOTE", app.config.get("RCLONE_REMOTE")
                )
                app.config["RCLONE_PATH"] = get_config("RCLONE_PATH", app.config.get("RCLONE_PATH"))
            if inspector.has_table("background_jobs"):
                from app.jobs import BackgroundJobService

                recovered = BackgroundJobService.recover_stale_jobs()
                if recovered:
                    app.logger.warning(
                        "Recuperados %s locks obsoletos em background_jobs.", recovered
                    )
        except Exception as e:
            app.logger.warning(
                f"Aviso durante leitura de system_settings (modo inicial de migração): {e}"
            )

    # Inicialização das extensões do ecossistema Flask
    migrate.init_app(app, db)
    login_manager.init_app(app)
    csrf.init_app(app)

    # Registo modular dos Blueprints
    from app.astrometry.routes import astrometry_bp
    from app.auth.routes import auth_bp
    from app.backup.routes import backup_bp
    from app.config.routes import config_bp
    from app.dashboard.routes import dashboard_bp
    from app.ephemeris.routes import ephemeris_bp
    from app.gallery.routes import gallery_bp
    from app.health.routes import health_bp
    from app.observations.routes import observations_bp
    from app.planner.routes import planner_bp
    from app.sync.routes import sync_bp
    from app.telescopius.routes import telescopius_bp
    from app.weather.routes import weather_bp

    app.register_blueprint(auth_bp, url_prefix="/auth")
    app.register_blueprint(gallery_bp, url_prefix="/gallery")
    # Sem prefixo: /healthz e /readyz (sondas públicas para systemd/monitorização).
    app.register_blueprint(health_bp)
    app.register_blueprint(astrometry_bp, url_prefix="/astrometry")
    app.register_blueprint(ephemeris_bp, url_prefix="/ephemeris")
    app.register_blueprint(telescopius_bp, url_prefix="/telescopius")
    app.register_blueprint(backup_bp, url_prefix="/backup")
    app.register_blueprint(dashboard_bp, url_prefix="/")
    app.register_blueprint(config_bp, url_prefix="/config")
    app.register_blueprint(observations_bp, url_prefix="/observations")
    app.register_blueprint(planner_bp, url_prefix="/planner")
    app.register_blueprint(weather_bp, url_prefix="/weather")
    # API JSON de sincronização móvel (Bearer token, sem CSRF de sessão).
    app.register_blueprint(sync_bp, url_prefix="/api/sync")
    csrf.exempt(sync_bp)

    # Registo de páginas semânticas de erro
    register_error_handlers(app)

    @app.after_request
    def set_security_headers(response):
        """Adiciona headers de segurança base a todas as respostas."""
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        csp = current_app.config.get("CONTENT_SECURITY_POLICY")
        if csp:
            response.headers.setdefault("Content-Security-Policy", csp)
        permissions_policy = current_app.config.get("PERMISSIONS_POLICY")
        if permissions_policy:
            response.headers.setdefault("Permissions-Policy", permissions_policy)
        if request.is_secure:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    return app
