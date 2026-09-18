# SPDX-License-Identifier: GPL-2.0-only
import base64
import os
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.fernet import Fernet
from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from app import db, login_manager


def get_cipher_key():
    """Gera uma chave Fernet simétrica derivada de 32 bytes."""
    secret = os.getenv("FERNET_KEY") or os.getenv("SECRET_KEY", "dev-secret-key")
    key_bytes = sha256(secret.encode()).digest()
    return base64.urlsafe_b64encode(key_bytes)


cipher = Fernet(get_cipher_key())


def utc_now():
    """Devolve a data e hora atuais em UTC de forma compatível com Python 3.12+."""
    return datetime.now(UTC)


@login_manager.user_loader
def load_user(user_id):
    """Carrega o utilizador para a sessão do Flask-Login."""
    return User.query.get(int(user_id))


class AppConfig(db.Model):
    """Armazena pares chave/valor de configuração global da aplicação."""

    __tablename__ = "app_configs"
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


class GalleryImage(db.Model):
    """Regista astrofotografias guardadas no sistema."""

    __tablename__ = "gallery_images"

    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(256), nullable=False)
    title = db.Column(db.String(256))
    description = db.Column(db.Text)
    filepath = db.Column(db.String(512), nullable=False)
    thumb_path = db.Column(db.String(512))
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

    # Relação opcional com um registo no diário de observações
    observation_id = db.Column(
        db.Integer, db.ForeignKey("observations.id"), nullable=True, index=True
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

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def __repr__(self):
        return f"<CelestialObject {self.name}>"
