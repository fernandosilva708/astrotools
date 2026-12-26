# SPDX-License-Identifier: GPL-2.0-only
"""Testes de cobertura das rotas e validadores de ``app/config/routes.py``.

Cobrem os helpers de conversão/persistência de configuração, a validação dos
campos globais (Seestar, uploads, rclone), as acções de localização, a gestão
de perfil (username/e-mail/avatar/palavra-passe/chave Astrometry.net), o
endpoint de teste de autenticação e as validações do catálogo celestial.
"""

import gc
import io
from pathlib import Path
from unittest.mock import patch

from app import db
from app.astrometry.services import AstrometrySettingsService, ConnectivityService
from app.config.routes import safe_float, update_app_config
from app.models import CelestialObject, Location, SystemSetting, User


def _create_user(username: str, *, is_admin: bool = False, password: str = "password123") -> User:
    user = User(username=username, email=f"{username}@example.com", is_admin=is_admin)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, username: str, password: str = "password123"):
    return client.post("/auth/login", data={"username": username, "password": password})


def _location(user: User, name: str = "Local Teste", **overrides) -> Location:
    loc = Location(
        name=name,
        latitude=overrides.get("latitude", 38.7223),
        longitude=overrides.get("longitude", -9.1393),
        elevation=overrides.get("elevation", 45.0),
        timezone=overrides.get("timezone", "Europe/Lisbon"),
        user_id=user.id,
    )
    db.session.add(loc)
    db.session.commit()
    return loc


# ---------------------------------------------------------------------------
# Helpers unitários
# ---------------------------------------------------------------------------
def test_safe_float_converts_with_fallback():
    """``safe_float`` devolve o valor de recurso para None/vazio/inválido."""
    assert safe_float("3.5") == 3.5
    assert safe_float(None) == 0.0
    assert safe_float("") == 0.0
    assert safe_float("  ", 1.5) == 1.5
    assert safe_float("abc", 9.0) == 9.0


def test_update_app_config_creates_and_updates(app):
    """``update_app_config`` cria chaves novas e actualiza as existentes."""
    with app.app_context():
        update_app_config("CHAVE_NOVA", "valor-1")
        assert SystemSetting.query.filter_by(key="CHAVE_NOVA").one().value == "valor-1"
        assert app.config["CHAVE_NOVA"] == "valor-1"

        update_app_config("CHAVE_NOVA", "valor-2")
        assert SystemSetting.query.filter_by(key="CHAVE_NOVA").one().value == "valor-2"
        assert app.config["CHAVE_NOVA"] == "valor-2"


# ---------------------------------------------------------------------------
# Formulário de configuração global (apenas admin)
# ---------------------------------------------------------------------------
def test_global_seestar_host_validation(app, client):
    """O endereço do Seestar aceita IPv4/IPv6 puros; rejeita nomes e esvaziamento."""
    _create_user("cfg_host_admin", is_admin=True)
    _login(client, "cfg_host_admin")

    invalid = client.post("/config/", data={"seestar_host": "seestar.local"}, follow_redirects=True)
    assert invalid.status_code == 200
    assert "Endereço do Seestar inválido" in invalid.get_data(as_text=True)
    assert SystemSetting.query.filter_by(key="SEESTAR_HOST").first() is None

    valid = client.post("/config/", data={"seestar_host": "192.168.88.50"}, follow_redirects=True)
    assert valid.status_code == 200
    assert SystemSetting.query.filter_by(key="SEESTAR_HOST").one().value == "192.168.88.50"

    cleared = client.post("/config/", data={"seestar_host": ""}, follow_redirects=True)
    assert cleared.status_code == 200
    assert SystemSetting.query.filter_by(key="SEESTAR_HOST").one().value == ""


def test_global_seestar_key_path_validation(app, client):
    """O caminho da chave PEM é validado sintacticamente (sem exigir existência)."""
    _create_user("cfg_key_admin", is_admin=True)
    _login(client, "cfg_key_admin")

    invalid = client.post(
        "/config/", data={"seestar_key_path": "../chave.pem"}, follow_redirects=True
    )
    assert "não pode conter segmentos" in invalid.get_data(as_text=True)

    valid = client.post(
        "/config/", data={"seestar_key_path": "/home/pi/seestar.pem"}, follow_redirects=True
    )
    assert valid.status_code == 200
    assert (
        SystemSetting.query.filter_by(key="SEESTAR_KEY_PATH").one().value == "/home/pi/seestar.pem"
    )


def test_global_upload_and_rclone_validation(app, client, tmp_path):
    """Upload da galeria exige directório existente e gravável; rclone remote/path validados."""
    _create_user("cfg_rclone_admin", is_admin=True)
    _login(client, "cfg_rclone_admin")
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    missing = client.post(
        "/config/",
        data={"gallery_upload_path": str(tmp_path / "nao_existe")},
        follow_redirects=True,
    )
    assert "não existe" in missing.get_data(as_text=True)

    ok = client.post(
        "/config/", data={"gallery_upload_path": str(upload_dir)}, follow_redirects=True
    )
    assert ok.status_code == 200
    assert SystemSetting.query.filter_by(key="GALLERY_UPLOAD_FOLDER").one().value == str(upload_dir)

    bad_remote = client.post(
        "/config/", data={"rclone_remote": "gdrive/../x"}, follow_redirects=True
    )
    assert "não pode conter segmentos" in bad_remote.get_data(as_text=True)

    ok_remote = client.post("/config/", data={"rclone_remote": "gdrive"}, follow_redirects=True)
    assert ok_remote.status_code == 200
    assert SystemSetting.query.filter_by(key="RCLONE_REMOTE").one().value == "gdrive"

    bad_path = client.post(
        "/config/", data={"rclone_path": str(tmp_path / "nao_existe")}, follow_redirects=True
    )
    assert "não existe" in bad_path.get_data(as_text=True)


def test_global_db_backup_keep_validation(app, client):
    """A retenção de snapshots da base aceita inteiros 0-1000; rejeita inválidos."""
    _create_user("cfg_keep_admin", is_admin=True)
    _login(client, "cfg_keep_admin")

    ok = client.post("/config/", data={"db_backup_keep": "7"}, follow_redirects=True)
    assert ok.status_code == 200
    assert SystemSetting.query.filter_by(key="DB_BACKUP_KEEP").one().value == "7"

    zero = client.post("/config/", data={"db_backup_keep": "0"}, follow_redirects=True)
    assert zero.status_code == 200
    assert SystemSetting.query.filter_by(key="DB_BACKUP_KEEP").one().value == "0"

    invalid = client.post("/config/", data={"db_backup_keep": "abc"}, follow_redirects=True)
    assert invalid.status_code == 200
    assert "Número de cópias inválido" in invalid.get_data(as_text=True)
    # O valor anterior é preservado quando a validação falha.
    assert SystemSetting.query.filter_by(key="DB_BACKUP_KEEP").one().value == "0"

    negative = client.post("/config/", data={"db_backup_keep": "-1"}, follow_redirects=True)
    assert "Número de cópias inválido" in negative.get_data(as_text=True)

    cleared = client.post("/config/", data={"db_backup_keep": ""}, follow_redirects=True)
    assert cleared.status_code == 200
    assert SystemSetting.query.filter_by(key="DB_BACKUP_KEEP").one().value == ""


# ---------------------------------------------------------------------------
# Acções de localização e validação de coordenadas
# ---------------------------------------------------------------------------
def test_set_and_delete_own_location(app, client):
    """Definir a localização predefinida e eliminá-la actualiza o perfil."""
    user = _create_user("cfg_loc_user")
    _login(client, "cfg_loc_user")
    loc = _location(user, "Base Teste")

    resp = client.post(
        "/config/",
        data={"action": "set_default_location", "location_id": str(loc.id)},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "Localização predefinida alterada" in resp.get_data(as_text=True)
    db.session.refresh(user)
    assert user.default_location_id == loc.id

    resp = client.post(
        "/config/",
        data={"action": "delete_location", "location_id": str(loc.id)},
        follow_redirects=True,
    )
    assert "Localização eliminada" in resp.get_data(as_text=True)
    assert db.session.get(Location, loc.id) is None
    db.session.refresh(user)
    assert user.default_location_id is None


def test_remove_astrometry_key_action(app, client):
    """A acção ``remove_astrometry_key`` limpa a chave cifrada do perfil."""
    user = _create_user("cfg_rmkey_user")
    user.astrometry_api_key = "chave-para-remover"
    db.session.commit()
    _login(client, "cfg_rmkey_user")

    resp = client.post("/config/", data={"action": "remove_astrometry_key"}, follow_redirects=True)
    assert resp.status_code == 200
    assert "removida com sucesso" in resp.get_data(as_text=True)
    db.session.refresh(user)
    assert user.astrometry_api_key is None


def test_new_location_coordinate_validation(app, client):
    """Latitude/longitude/altitude fora dos intervalos são rejeitadas com flash."""
    _create_user("cfg_coords_user")
    _login(client, "cfg_coords_user")

    resp = client.post(
        "/config/",
        data={
            "loc_name": "Local Ruim",
            "lat": "95",
            "lon": "-181",
            "elev": "20000",
            "loc_timezone": "Europe/Lisbon",
        },
        follow_redirects=True,
    )
    body = resp.get_data(as_text=True)
    assert "latitude deve estar entre -90 e 90" in body
    assert "longitude deve estar entre -180 e 180" in body
    assert "altitude deve estar entre -500 e 10000" in body
    assert Location.query.filter_by(name="Local Ruim").first() is None


# ---------------------------------------------------------------------------
# Validação de perfil: username, e-mail e palavra-passe
# ---------------------------------------------------------------------------
def test_profile_username_validation(app, client):
    """Username curto/inválido ou duplicado é rejeitado."""
    _create_user("cfg_perf_main")
    _create_user("cfg_perf_taken")
    _login(client, "cfg_perf_main")

    short = client.post("/config/", data={"username": "ab"}, follow_redirects=True)
    assert "Nome de utilizador inválido" in short.get_data(as_text=True)

    invalid_chars = client.post("/config/", data={"username": "user name!"}, follow_redirects=True)
    assert "Nome de utilizador inválido" in invalid_chars.get_data(as_text=True)

    taken = client.post("/config/", data={"username": "cfg_perf_taken"}, follow_redirects=True)
    assert "Nome de utilizador já em uso" in taken.get_data(as_text=True)


def test_profile_email_validation(app, client):
    """E-mail inválido ou registado noutro perfil é rejeitado."""
    _create_user("cfg_mail_main")
    _create_user("cfg_mail_taken")
    _login(client, "cfg_mail_main")

    invalid = client.post("/config/", data={"email": "nao-e-mail"}, follow_redirects=True)
    assert "Endereço de e-mail inválido" in invalid.get_data(as_text=True)

    taken = client.post(
        "/config/", data={"email": "cfg_mail_taken@example.com"}, follow_redirects=True
    )
    assert "E-mail já registado noutro perfil" in taken.get_data(as_text=True)


def test_password_change_flow(app, client):
    """Palavra-passe actual errada e política fraca são rejeitadas; a troca válida funciona."""
    user = _create_user("cfg_pw_user")
    _login(client, "cfg_pw_user")

    wrong = client.post(
        "/config/",
        data={"current_password": "errada", "new_password": "NovaSenha123"},
        follow_redirects=True,
    )
    assert "palavra-passe atual está incorreta" in wrong.get_data(as_text=True)

    weak = client.post(
        "/config/",
        data={"current_password": "password123", "new_password": "curta"},
        follow_redirects=True,
    )
    assert "pelo menos 8 caracteres" in weak.get_data(as_text=True)

    ok = client.post(
        "/config/",
        data={"current_password": "password123", "new_password": "NovaSenha123"},
        follow_redirects=True,
    )
    assert ok.status_code == 200
    db.session.refresh(user)
    assert user.check_password("NovaSenha123")


# ---------------------------------------------------------------------------
# Avatar e chave da Astrometry.net
# ---------------------------------------------------------------------------
def test_avatar_upload_replacement_and_serve(app, client):
    """Upload válido guarda/substitui o avatar; formatos inválidos são recusados."""
    user = _create_user("cfg_avatar_user")
    # Usa o directório real de avatares (git-ignorado) e limpa os ficheiros no fim.
    avatar_dir = Path(app.root_path).parent / "uploads" / "avatars"
    created: list[Path] = []
    _login(client, "cfg_avatar_user")

    try:
        bad = client.post(
            "/config/",
            data={"avatar": (io.BytesIO(b"bmp-bytes"), "avatar.bmp")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert "Formato de avatar inválido" in bad.get_data(as_text=True)
        db.session.refresh(user)
        assert user.avatar_filename is None

        good = client.post(
            "/config/",
            data={"avatar": (io.BytesIO(b"\x89PNG-fake"), "avatar.png")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert good.status_code == 200
        db.session.refresh(user)
        first_name = f"user_{user.id}_avatar.png"
        assert user.avatar_filename == first_name
        first_path = avatar_dir / first_name
        created.append(first_path)
        assert first_path.exists()

        served = client.get(f"/config/avatar/{first_name}")
        assert served.status_code == 200
        # Liberta a resposta por referência; no Windows o ficheiro fica bloqueado
        # até ser recollecto pelo garbage collector.
        del served
        gc.collect()

        # Substituição actualiza o avatar do perfil.
        client.post(
            "/config/",
            data={"avatar": (io.BytesIO(b"jpeg-bytes"), "avatar.jpg")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        db.session.refresh(user)
        second_name = f"user_{user.id}_avatar.jpg"
        assert user.avatar_filename == second_name
        created.append(avatar_dir / second_name)
        assert (avatar_dir / second_name).exists()
        # A remoção do avatar anterior é best-effort na rota (pode falhar se o
        # ficheiro estiver bloqueado, como no Windows); valida-se apenas o nome.
    finally:
        gc.collect()
        for path in created:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def test_avatar_upload_tolera_falha_ao_remover_avatar_anterior(app, client):
    """Se o avatar anterior não pode ser removido (é um directório), a rota continua."""
    user = _create_user("cfg_avatar_falha")
    # Usa o directório real de avatares (git-ignorado) e limpa no fim.
    avatar_dir = Path(app.root_path).parent / "uploads" / "avatars"
    avatar_dir.mkdir(parents=True, exist_ok=True)
    # O "avatar anterior" é um directório: unlink() lança OSError em qualquer SO
    # (IsADirectoryError no Linux, PermissionError no Windows).
    dir_avatar = avatar_dir / f"user_{user.id}_diretorio"
    dir_avatar.mkdir(exist_ok=True)
    user.avatar_filename = dir_avatar.name
    db.session.commit()
    _login(client, "cfg_avatar_falha")

    try:
        resp = client.post(
            "/config/",
            data={"avatar": (io.BytesIO(b"\x89PNG-fake"), "avatar.png")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert resp.status_code == 200
        db.session.refresh(user)
        new_name = f"user_{user.id}_avatar.png"
        assert user.avatar_filename == new_name
        assert (avatar_dir / new_name).exists()
    finally:
        gc.collect()
        for path in (avatar_dir / f"user_{user.id}_avatar.png", dir_avatar):
            try:
                if path.is_dir():
                    path.rmdir()
                else:
                    path.unlink(missing_ok=True)
            except OSError:
                pass


def test_astrometry_key_update_and_mask_ignored(app, client):
    """A chave nova é cifrada/guardada; valores mascarados (com '*') são ignorados."""
    user = _create_user("cfg_key_user")
    _login(client, "cfg_key_user")

    client.post("/config/", data={"astrometry_key": "chave-nova-abc"}, follow_redirects=True)
    db.session.refresh(user)
    assert user.astrometry_api_key == "chave-nova-abc"

    masked = AstrometrySettingsService.mask_key("chave-nova-abc")
    client.post("/config/", data={"astrometry_key": masked}, follow_redirects=True)
    db.session.refresh(user)
    assert user.astrometry_api_key == "chave-nova-abc"


# ---------------------------------------------------------------------------
# POST /config/test-astrometry
# ---------------------------------------------------------------------------
def test_test_astrometry_without_key_is_400(app, client):
    """Sem chave de utilizador nem configurada na app → 400."""
    _create_user("cfg_testkey_none")
    _login(client, "cfg_testkey_none")
    with patch.dict(app.config, clear=False, values={"ASTROMETRY_API_KEY": ""}):
        resp = client.post("/config/test-astrometry")
    assert resp.status_code == 400
    payload = resp.get_json()
    assert payload["success"] is False
    assert payload["error_key"] == "config_test_no_key"


def test_test_astrometry_without_internet_is_503(app, client):
    """Sem ligação à Internet → 503."""
    user = _create_user("cfg_testkey_noint")
    user.astrometry_api_key = "chave-abc"
    db.session.commit()
    _login(client, "cfg_testkey_noint")
    with patch.object(ConnectivityService, "check_internet", return_value=False):
        resp = client.post("/config/test-astrometry")
    assert resp.status_code == 503
    payload = resp.get_json()
    assert payload["success"] is False
    assert payload["error_key"] == "config_test_no_internet"


def test_test_astrometry_success(app, client):
    """Ligação e autenticação OK → JSON de sucesso."""
    user = _create_user("cfg_testkey_ok")
    user.astrometry_api_key = "chave-abc"
    db.session.commit()
    _login(client, "cfg_testkey_ok")
    with (
        patch.object(ConnectivityService, "check_internet", return_value=True),
        patch.object(
            AstrometrySettingsService, "test_connection", return_value=(True, "Autenticação OK")
        ),
    ):
        resp = client.post("/config/test-astrometry")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["success"] is True
    assert payload["message"] == "Autenticação OK"


# ---------------------------------------------------------------------------
# Catálogo celestial: acções inválidas e validações em falta
# ---------------------------------------------------------------------------
def test_catalog_invalid_action_is_400(app, client):
    """Uma acção desconhecida no formulário do catálogo devolve 400."""
    _create_user("cfg_cat_bad", is_admin=True)
    _login(client, "cfg_cat_bad")
    resp = client.post("/config/catalog", data={"action": "xyz"})
    assert resp.status_code == 400


def test_catalog_required_fields_and_ranges(app, client):
    """Nome/AR/declinação em falta e magnitude/tamanho inválidos são rejeitados."""
    _create_user("cfg_cat_vals", is_admin=True)
    _login(client, "cfg_cat_vals")

    missing = client.post(
        "/config/catalog",
        data={"action": "create", "name": "", "ra": "", "dec": ""},
        follow_redirects=True,
    )
    body = missing.get_data(as_text=True)
    assert "nome do alvo é obrigatório" in body
    assert "ascensão reta é obrigatória" in body
    assert "declinação é obrigatória" in body

    bad_mag = client.post(
        "/config/catalog",
        data={"action": "create", "name": "Alvo Mag", "ra": "1", "dec": "2", "magnitude": "abc"},
        follow_redirects=True,
    )
    assert "magnitude deve ser numérica" in bad_mag.get_data(as_text=True)

    range_mag = client.post(
        "/config/catalog",
        data={"action": "create", "name": "Alvo Mag2", "ra": "1", "dec": "2", "magnitude": "35"},
        follow_redirects=True,
    )
    assert "magnitude deve estar entre -30 e 30" in range_mag.get_data(as_text=True)

    bad_size = client.post(
        "/config/catalog",
        data={"action": "create", "name": "Alvo Size", "ra": "1", "dec": "2", "size_arcmin": "abc"},
        follow_redirects=True,
    )
    assert "tamanho angular deve ser numérico" in bad_size.get_data(as_text=True)

    negative_size = client.post(
        "/config/catalog",
        data={"action": "create", "name": "Alvo Size2", "ra": "1", "dec": "2", "size_arcmin": "-5"},
        follow_redirects=True,
    )
    assert "tamanho angular não pode ser negativo" in negative_size.get_data(as_text=True)

    long_fields = client.post(
        "/config/catalog",
        data={
            "action": "create",
            "name": "Alvo Longos",
            "ra": "1",
            "dec": "2",
            "category": "x" * 65,
            "description": "y" * 2001,
        },
        follow_redirects=True,
    )
    body = long_fields.get_data(as_text=True)
    assert "categoria deve ter no máximo 64" in body
    assert "descrição deve ter no máximo 2000" in body


def test_catalog_comma_decimal_separator(app, client):
    """O separador decimal vírgula é aceite na criação de alvos."""
    _create_user("cfg_cat_comma", is_admin=True)
    _login(client, "cfg_cat_comma")

    resp = client.post(
        "/config/catalog",
        data={"action": "create", "name": "Alvo Virgula", "ra": "1,5", "dec": "-2,5"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    obj = CelestialObject.query.filter_by(name="Alvo Virgula").one()
    assert obj.ra == 1.5
    assert obj.dec == -2.5


def test_catalog_update_duplicate_name_rejected(app, client):
    """Na edição, um nome que já existe noutro alvo é rejeitado."""
    _create_user("cfg_cat_dup", is_admin=True)
    _login(client, "cfg_cat_dup")
    db.session.add_all(
        [
            CelestialObject(name="Alvo A", ra=1.0, dec=1.0),
            CelestialObject(name="Alvo B", ra=2.0, dec=2.0),
        ]
    )
    db.session.commit()
    obj_b = CelestialObject.query.filter_by(name="Alvo B").one()

    resp = client.post(
        "/config/catalog",
        data={
            "action": "update",
            "object_id": str(obj_b.id),
            "name": "Alvo A",
            "ra": "2.0",
            "dec": "2.0",
        },
        follow_redirects=True,
    )
    # Jinja escapa as aspas simples no flash; verificar sem elas.
    assert "Já existe um alvo chamado" in resp.get_data(as_text=True)
    db.session.refresh(obj_b)
    assert obj_b.name == "Alvo B"


def test_catalog_update_with_errors_redirects_to_edit(app, client):
    """Actualização inválida volta à vista de edição sem alterar o alvo."""
    _create_user("cfg_cat_edit", is_admin=True)
    _login(client, "cfg_cat_edit")
    obj = CelestialObject(name="Alvo Orig", ra=5.0, dec=10.0)
    db.session.add(obj)
    db.session.commit()

    resp = client.post(
        "/config/catalog",
        data={
            "action": "update",
            "object_id": str(obj.id),
            "name": "Alvo Orig",
            "ra": "25",
            "dec": "10",
        },
        follow_redirects=True,
    )
    assert "ascensão reta deve estar entre 0 e 24" in resp.get_data(as_text=True)
    db.session.refresh(obj)
    assert obj.ra == 5.0
