# SPDX-License-Identifier: GPL-2.0-only
import base64
import os
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.fernet import Fernet
from flask_login import UserMixin
from sqlalchemy import text as sa_text
from werkzeug.security import check_password_hash, generate_password_hash

from app import db, login_manager


def get_cipher_key():
    """Gera uma chave Fernet simétrica a partir de uma FERNET_KEY dedicada.

    A chave Fernet deve ser configurada via variável de ambiente ``FERNET_KEY``.
    Esta abordagem garante que a encriptação de campos sensíveis (ex: chaves de API)
    não fique acoplada ao SECRET_KEY usado para sessões e CSRF.

    Quando ``FERNET_KEY`` não está definida (ex: ambiente de testes), recua para o
    antigo comportamento de derivar a chave a partir de ``SECRET_KEY`` para manter
    compatibilidade com dados existentes. Em produção a derivação silenciosa é
    proibida: exige-se ``FERNET_KEY`` válida (ou ``ALLOW_FERNET_FALLBACK=1`` para
    uma migração legada explícita).
    """
    from config import is_valid_fernet_key

    producao = os.getenv("APP_ENV") == "production"
    permete_fallback_legado = os.getenv("ALLOW_FERNET_FALLBACK", "0") == "1"
    fernet_key = os.getenv("FERNET_KEY")

    if producao and not permete_fallback_legado and not is_valid_fernet_key(fernet_key):
        raise ValueError(
            "ERRO DE SEGURANÇA: FERNET_KEY válida é obrigatória em produção. "
            "Gere uma com: python -c "
            '"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
        )

    if fernet_key:
        # Tenta usar diretamente como chave Fernet válida (base64 de 32 bytes)
        try:
            Fernet(fernet_key.encode())
            return fernet_key.encode()
        except Exception:
            if producao and not permete_fallback_legado:
                raise ValueError("ERRO DE SEGURANÇA: FERNET_KEY inválida em produção.")
            # Deriva uma chave Fernet válida a partir da string fornecida (legado)
            key_bytes = sha256(fernet_key.encode()).digest()
            return base64.urlsafe_b64encode(key_bytes)

    # Fallback para testes / instalações antigas (não recomendado em produção)
    secret = os.getenv("SECRET_KEY", "dev-secret-key")
    key_bytes = sha256(secret.encode()).digest()
    return base64.urlsafe_b64encode(key_bytes)


cipher = Fernet(get_cipher_key())


def utc_now():
    """Devolve a data e hora atuais em UTC de forma compatível com Python 3.12+."""
    return datetime.now(UTC)


@login_manager.user_loader
def load_user(user_id):
    """Carrega o utilizador para a sessão do Flask-Login.

    Um cookie de sessão manipulado pode conter um ID não numérico; devolver
    ``None`` (em vez de deixar ``int()`` levantar ``ValueError``) faz o
    Flask-Login tratar o pedido como anónimo sem 500.
    """
    try:
        user_pk = int(user_id)
    except (TypeError, ValueError):
        return None
    return db.session.get(User, user_pk)


class SystemSetting(db.Model):
    """Armazena pares chave/valor de configuração global da aplicação.

    Tabela única e canónica de configuração em runtime (renomeada de
    ``app_configs`` na migração ``e5f6a7b8c9d0``); a configuração estática
    sensível a ambiente continua no ``.env``/``config.py``.
    """

    __tablename__ = "system_settings"
    key = db.Column(db.String(128), primary_key=True)
    value = db.Column(db.String(512))

    def __init__(self, **kwargs):
        super().__init__(**kwargs)


class Location(db.Model):
    """Representa um local de observação astronómica com coordenadas e altitude."""

    __tablename__ = "locations"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(128), nullable=False)
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    elevation = db.Column(db.Float, default=0.0)
    timezone = db.Column(db.String(64), nullable=False, default="Europe/Lisbon")
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), index=True)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)


class User(UserMixin, db.Model):
    """Representa um utilizador da aplicação AstroTools."""

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256))
    created_at = db.Column(db.DateTime, default=utc_now, index=True)
    default_location_id = db.Column(
        db.Integer,
        db.ForeignKey("locations.id", use_alter=True, name="fk_user_default_location_id"),
        nullable=True,
    )
    default_location = db.relationship("Location", foreign_keys=[default_location_id])

    # Definições personalizadas do utilizador
    _astrometry_api_key = db.Column(db.String(256))
    telescopius_base_url = db.Column(db.String(256), default="https://telescopius.com")
    avatar_filename = db.Column(db.String(256), nullable=True)
    is_admin = db.Column(db.Boolean, nullable=False, default=False)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    @property
    def astrometry_api_key(self):
        """Devolve a chave da API do Astrometry.net desencriptada em memória."""
        if not self._astrometry_api_key:
            return None
        try:
            return cipher.decrypt(self._astrometry_api_key.encode()).decode()
        except Exception:
            return None

    @astrometry_api_key.setter
    def astrometry_api_key(self, value):
        """Encripta a chave da API antes de a persistir na base de dados."""
        if not value:
            self._astrometry_api_key = None
        else:
            self._astrometry_api_key = cipher.encrypt(value.encode()).decode()

    # Relações: um utilizador pode ter várias imagens e observações
    images = db.relationship("GalleryImage", backref="author", lazy="dynamic")
    observations = db.relationship("Observation", backref="observer", lazy="dynamic")

    def set_password(self, password):
        """Gera o hash criptográfico da palavra-passe."""
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        """Valida a palavra-passe fornecida contra o hash armazenado."""
        return check_password_hash(self.password_hash, password)

    def __repr__(self):
        return f"<User {self.username}>"


class BackupSession(db.Model):
    """Regista cada execução da Fase B do pipeline de cópia (rclone) para auditoria.

    Partilhado entre o botão da UI e o systemd timer (``scripts/backup-sync.py``),
    que competem pelo mesmo lock atómico em ``background_jobs``.
    """

    __tablename__ = "backup_sessions"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    started_at = db.Column(db.DateTime, default=utc_now, nullable=False, index=True)
    finished_at = db.Column(db.DateTime, nullable=True)
    # running | completed | partial | failed | timeout
    status = db.Column(db.String(16), nullable=False, default="running", index=True)
    # ui | timer | cli
    triggered_by = db.Column(db.String(16), nullable=False, default="ui")
    source_path = db.Column(db.String(512), nullable=True)
    remote_dest = db.Column(db.String(512), nullable=True)
    total_files = db.Column(db.Integer, nullable=False, default=0)
    total_bytes = db.Column(db.BigInteger, nullable=False, default=0)
    copied_files = db.Column(db.Integer, nullable=False, default=0)
    copied_bytes = db.Column(db.BigInteger, nullable=False, default=0)
    verified_files = db.Column(db.Integer, nullable=False, default=0)
    rclone_exit_code = db.Column(db.Integer, nullable=True)
    error_sample = db.Column(db.Text, nullable=True)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def __repr__(self):
        return f"<BackupSession #{self.id} [{self.status}] {self.triggered_by}>"


class GalleryImage(db.Model):
    """Regista astrofotografias guardadas no sistema."""

    __tablename__ = "gallery_images"

    # Deduplicação por conteúdo: um mesmo ficheiro (sha256) nunca é importado
    # duas vezes para o mesmo utilizador (I3). O índice é parcial para não
    # bloquear linhas antigas sem hash calculado.
    __table_args__ = (
        db.Index(
            "uq_gallery_images_user_sha256",
            "user_id",
            "sha256",
            unique=True,
            sqlite_where=sa_text("sha256 IS NOT NULL"),
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(256), nullable=False)
    title = db.Column(db.String(256))
    description = db.Column(db.Text)
    filepath = db.Column(db.String(512), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), index=True)
    created_at = db.Column(db.DateTime, default=utc_now, index=True)

    # Dados de resolução astrométrica (Plate Solve)
    ra = db.Column(db.Float)  # Ascensão Reta em graus
    dec = db.Column(db.Float)  # Declinação em graus
    plate_solved = db.Column(db.Boolean, default=False, index=True)
    astrometry_job_id = db.Column(db.String(64))

    # Metadados específicos do Seestar ou de ficheiros FITS
    target_name = db.Column(db.String(128))
    exposure_time = db.Column(db.Float)
    gain = db.Column(db.Integer)
    captured_at = db.Column(db.DateTime)

    # Estado de sincronização com o serviço externo rclone
    backup_status = db.Column(db.Boolean, default=False, index=True)

    # Pipeline de cópia em duas fases (Seestar -> Pi -> Cloud).
    # ``upload_status`` é a fonte de verdade: pending -> uploaded -> purged.
    # ``backup_status`` continua a ser escrito em simultâneo por compatibilidade
    # com os filtros existentes (galeria/dashboard), mas é derivado destes estados.
    sha256 = db.Column(db.String(64), nullable=True)
    file_size = db.Column(db.BigInteger, nullable=True)
    file_mtime = db.Column(db.DateTime, nullable=True)
    upload_status = db.Column(db.String(16), nullable=False, default="pending", index=True)
    upload_session_id = db.Column(
        db.Integer,
        db.ForeignKey("backup_sessions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    remote_path = db.Column(db.String(512), nullable=True)
    uploaded_at = db.Column(db.DateTime, nullable=True)
    verified_at = db.Column(db.DateTime, nullable=True)
    purged_at = db.Column(db.DateTime, nullable=True)

    # Relação opcional com um registo no diário de observações
    observation_id = db.Column(
        db.Integer, db.ForeignKey("observations.id"), nullable=True, index=True
    )

    # Relação: histórico de tentativas de plate solve associadas
    plate_solve_attempts = db.relationship(
        "PlateSolveAttempt",
        backref="gallery_image",
        lazy="dynamic",
        foreign_keys="PlateSolveAttempt.image_id",
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def __repr__(self):
        return f"<GalleryImage {self.filename}>"


class Observation(db.Model):
    """Regista uma sessão de observação no diário de bordo."""

    __tablename__ = "observations"

    id = db.Column(db.Integer, primary_key=True)
    target = db.Column(db.String(128), nullable=False)
    notes = db.Column(db.Text)
    observed_at = db.Column(db.DateTime, index=True)
    ra = db.Column(db.Float)
    dec = db.Column(db.Float)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), index=True)
    created_at = db.Column(db.DateTime, default=utc_now, index=True)

    # Relação: uma observação pode ter várias imagens associadas
    images = db.relationship("GalleryImage", backref="observation", lazy="dynamic")
    plate_solve_attempts = db.relationship(
        "PlateSolveAttempt",
        backref="observation",
        lazy="dynamic",
        foreign_keys="PlateSolveAttempt.observation_id",
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def __repr__(self):
        return f"<Observation {self.target}>"


class CelestialObject(db.Model):
    """Catálogo dinâmico de objetos celestes (DSOs, estrelas, planetas)."""

    __tablename__ = "celestial_objects"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(128), unique=True, nullable=False, index=True)
    ra = db.Column(db.Float, nullable=False)  # Ascensão Reta em horas
    dec = db.Column(db.Float, nullable=False)  # Declinação em graus
    category = db.Column(db.String(64), default="DSO", index=True)
    description = db.Column(db.Text)
    # Dados físicos para triagem de alvos (catálogo Messier e objetos DB)
    magnitude = db.Column(db.Float)  # Magnitude aparente (None = desconhecida)
    size_arcmin = db.Column(db.Float)  # Tamanho angular em minutos de arco

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def __repr__(self):
        return f"<CelestialObject {self.name}>"


class PlateSolveAttempt(db.Model):
    """Regista o histórico e auditoria de cada tentativa de plate solving (ASTAP ou Astrometry.net)."""

    __tablename__ = "plate_solve_attempts"

    id = db.Column(db.Integer, primary_key=True)

    # Associações opcionais (mantidas a NULL se a imagem/observação for eliminada)
    image_id = db.Column(
        db.Integer,
        db.ForeignKey("gallery_images.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    observation_id = db.Column(
        db.Integer,
        db.ForeignKey("observations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Metadados do ficheiro de entrada
    image_path = db.Column(db.String(512), nullable=False)
    filename = db.Column(db.String(256), nullable=True)

    # Parâmetros de execução
    method = db.Column(db.String(32), nullable=False, index=True)  # ASTAP, ASTROMETRY_NET
    attempt_order = db.Column(
        db.Integer, default=1, nullable=False
    )  # 1 = ASTAP, 2 = Astrometry.net

    # Estado e diagnóstico
    status = db.Column(db.String(64), nullable=False, index=True)
    # Estados: INICIADA, SUCESSO, FALHOU, TIMEOUT, ASTAP_INDISPONIVEL,
    # SEM_INTERNET, API_NAO_CONFIGURADA, FALHA_AUTENTICACAO, FALHA_SUBMISSAO,
    # FALHA_PROCESSAMENTO_REMOTO, SOLUCAO_INVALIDA, CANCELADA
    message = db.Column(db.String(512), nullable=True)
    error_detail = db.Column(db.Text, nullable=True)  # Informação técnica sem segredos

    # Métricas temporais
    started_at = db.Column(db.DateTime, default=utc_now, nullable=False, index=True)
    finished_at = db.Column(db.DateTime, nullable=True)
    duration_ms = db.Column(db.Integer, nullable=True)

    # Identificadores técnicos do solver
    exit_code = db.Column(db.Integer, nullable=True)  # Código de retorno ASTAP
    remote_id = db.Column(
        db.String(128), nullable=True
    )  # submission_id ou job_id do Astrometry.net

    # Resultados astronómicos obtidos (em graus decimais e unidades normalizadas)
    ra = db.Column(db.Float, nullable=True)  # Ascensão Reta em graus decimais
    dec = db.Column(db.Float, nullable=True)  # Declinação em graus decimais
    scale_arcsec_per_pixel = db.Column(db.Float, nullable=True)  # Escala em arcsec/pixel
    orientation_deg = db.Column(db.Float, nullable=True)  # Orientação / rotação em graus
    fov_width_deg = db.Column(db.Float, nullable=True)  # Largura do campo em graus
    fov_height_deg = db.Column(db.Float, nullable=True)  # Altura do campo em graus
    solution_quality = db.Column(db.String(128), nullable=True)  # RMS, estrelas detetadas, etc.
    wcs_file = db.Column(db.String(512), nullable=True)  # Caminho do ficheiro WCS gerado
    result_metadata = db.Column(db.JSON, nullable=True)  # Dados estruturados adicionais em JSON

    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    updated_at = db.Column(db.DateTime, default=utc_now, onupdate=utc_now, nullable=False)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def __repr__(self):
        return f"<PlateSolveAttempt #{self.id} {self.method} [{self.status}]>"


class BackgroundJob(db.Model):
    """Regista estado persistente e lock atómico de tarefas em segundo plano."""

    __tablename__ = "background_jobs"

    id = db.Column(db.Integer, primary_key=True)
    job_type = db.Column(db.String(64), nullable=False, index=True)
    resource_key = db.Column(db.String(128), nullable=False, unique=True, index=True)
    status = db.Column(db.String(32), nullable=False, default="idle", index=True)
    running = db.Column(db.Boolean, nullable=False, default=False, index=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    worker_pid = db.Column(db.Integer, nullable=True)
    last_result = db.Column(db.String(512), nullable=True)
    last_count = db.Column(db.Integer, nullable=False, default=0)
    last_run_at = db.Column(db.DateTime, nullable=True)
    started_at = db.Column(db.DateTime, nullable=True)
    heartbeat_at = db.Column(db.DateTime, nullable=True)
    finished_at = db.Column(db.DateTime, nullable=True)
    updated_at = db.Column(db.DateTime, default=utc_now, onupdate=utc_now, nullable=False)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def __repr__(self):
        return f"<BackgroundJob {self.job_type}:{self.resource_key} [{self.status}]>"


class ExternalCache(db.Model):
    """Cache persistente com TTL para respostas meteorológicas e catálogos externos."""

    __tablename__ = "external_cache"

    cache_key = db.Column(db.String(256), primary_key=True)
    payload = db.Column(db.Text, nullable=False)
    fetched_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def __repr__(self):
        return f"<ExternalCache {self.cache_key}>"
