# SPDX-License-Identifier: GPL-2.0-only
"""Testes dos modelos de dados: encriptação de chaves, loader de sessão e reprs."""

import base64

from app import db
from app.models import (
    BackgroundJob,
    BackupSession,
    CelestialObject,
    ExternalCache,
    GalleryImage,
    Observation,
    PlateSolveAttempt,
    User,
    get_cipher_key,
)


def test_get_cipher_key_fernet_valida(monkeypatch):
    """Uma FERNET_KEY válida é usada diretamente como chave."""
    from cryptography.fernet import Fernet

    valida = Fernet.generate_key().decode()
    monkeypatch.setenv("FERNET_KEY", valida)
    assert get_cipher_key() == valida.encode()


def test_get_cipher_key_fernet_invalida_derivada(monkeypatch):
    """Uma FERNET_KEY inválida é derivada via SHA-256 numa chave Fernet válida."""
    from cryptography.fernet import Fernet

    monkeypatch.setenv("FERNET_KEY", "chave-arbitraria-nao-fernet")
    resultado = get_cipher_key()
    # Deve ser um token Fernet válido (32 bytes em base64 urlsafe).
    Fernet(resultado)
    assert len(base64.urlsafe_b64decode(resultado)) == 32


def test_get_cipher_key_sem_fernet_recua_para_secret(monkeypatch):
    """Sem FERNET_KEY, a chave deriva do SECRET_KEY (compatibilidade legada)."""
    from cryptography.fernet import Fernet

    monkeypatch.delenv("FERNET_KEY", raising=False)
    monkeypatch.setenv("SECRET_KEY", "segredo-de-teste")
    resultado = get_cipher_key()
    Fernet(resultado)  # não deve levantar exceção
    assert len(base64.urlsafe_b64decode(resultado)) == 32


def test_load_user_existente_e_inexistente(app):
    """O user_loader devolve o utilizador quando existe e None caso contrário."""
    from app import login_manager

    # O decorador @login_manager.user_loader regista o callback; o nome no
    # módulo fica tipado como None, por isso acede-se via user_callback.
    callback = login_manager.user_callback
    assert callback is not None
    with app.app_context():
        utilizador = User(username="loader_user", email="loader@example.com")
        utilizador.set_password("password-segura-1")
        db.session.add(utilizador)
        db.session.commit()

        carregado = callback(str(utilizador.id))
        assert carregado is not None
        assert carregado.username == "loader_user"
        assert callback("999999") is None


def test_astrometry_api_key_cifrada_e_corrompida(app):
    """A chave da API faz roundtrip; um valor corrompido devolve None."""
    with app.app_context():
        utilizador = User(username="chave_user", email="chave@example.com")
        utilizador.astrometry_api_key = "chave-segura-xyz"
        assert utilizador.astrometry_api_key == "chave-segura-xyz"

        # Simula dados corrompidos na base de dados (falha de desencriptação).
        utilizador._astrometry_api_key = "isto-nao-e-um-token-fernet"
        assert not utilizador.astrometry_api_key

        # Limpar a chave também funciona (setter com valor vazio).
        utilizador.astrometry_api_key = ""
        assert not utilizador.astrometry_api_key


def test_repr_user():
    """O __repr__ do utilizador inclui o nome de utilizador."""
    assert repr(User(username="ana")) == "<User ana>"


def test_repr_backup_session():
    """O __repr__ da sessão de cópia inclui id, estado e origem."""
    sessao = BackupSession(id=3, status="completed", triggered_by="cli")
    assert repr(sessao) == "<BackupSession #3 [completed] cli>"


def test_repr_gallery_image():
    """O __repr__ da imagem inclui o nome do ficheiro."""
    assert repr(GalleryImage(filename="m31.fits")) == "<GalleryImage m31.fits>"


def test_repr_observation():
    """O __repr__ da observação inclui o alvo."""
    assert repr(Observation(target="M31")) == "<Observation M31>"


def test_repr_celestial_object():
    """O __repr__ do objeto celeste inclui o nome."""
    assert repr(CelestialObject(name="M31")) == "<CelestialObject M31>"


def test_repr_plate_solve_attempt():
    """O __repr__ da tentativa de solve inclui id, método e estado."""
    tentativa = PlateSolveAttempt(id=7, method="ASTAP", status="SUCESSO")
    assert repr(tentativa) == "<PlateSolveAttempt #7 ASTAP [SUCESSO]>"


def test_repr_background_job():
    """O __repr__ do trabalho em segundo plano inclui tipo, chave e estado."""
    job = BackgroundJob(job_type="solve", resource_key="img:1", status="idle")
    assert repr(job) == "<BackgroundJob solve:img:1 [idle]>"


def test_repr_external_cache():
    """O __repr__ da cache externa inclui a chave."""
    assert repr(ExternalCache(cache_key="tonight:1")) == "<ExternalCache tonight:1>"


def test_cipher_global_esta_inicializado():
    """O módulo cipher global arranca com uma chave Fernet válida."""
    import app.models as models_module

    # O cipher é criado no import; garante que continua utilizável.
    token = models_module.cipher.encrypt(b"teste")
    assert models_module.cipher.decrypt(token) == b"teste"


def test_sessao_com_user_id_invalido_nao_rebenta(client, app):
    """IDs não numéricos no cookie de sessão não causam 500 (tratados como anónimo)."""
    with client.session_transaction() as sess:
        sess["_user_id"] = "nao-numerico"
    response = client.get("/gallery/")
    assert response.status_code in (302, 401)
    assert response.status_code != 500
