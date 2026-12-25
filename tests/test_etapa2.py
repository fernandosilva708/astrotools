# SPDX-License-Identifier: GPL-2.0-only
"""Testes de regressão da Etapa 2: efemérides, galeria, segurança e tempo."""

import importlib.util
import json
import math
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from app import db, get_runtime_config
from app.astrometry.services import AstapPlateSolver
from app.backup.routes import (
    get_backup_status,
    get_seestar_usb_status,
    run_rclone_task,
    run_seestar_usb_task,
)
from app.gallery.ingest import ingest_seestar_folder
from app.models import GalleryImage, Location, Observation, SystemSetting, User
from app.timezone_utils import (
    format_local_datetime,
    get_zoneinfo,
    local_input_to_utc_naive,
    to_local_time,
    validate_timezone_name,
)
from app.utils import get_gallery_upload_dir


def _create_user(username, *, is_admin=False, timezone_name=None):
    user = User(
        username=username,
        email=f"{username}@example.com",
        is_admin=is_admin,
    )
    user.set_password("password123")
    db.session.add(user)
    db.session.commit()
    if timezone_name:
        loc = Location(
            name=f"Local {username}",
            latitude=38.7223,
            longitude=-9.1393,
            elevation=45.0,
            timezone=timezone_name,
            user_id=user.id,
        )
        db.session.add(loc)
        db.session.commit()
        user.default_location_id = loc.id
        db.session.commit()
    return user


def _login(client, username):
    response = client.post("/auth/login", data={"username": username, "password": "password123"})
    assert response.status_code in (200, 302)


# ---------------------------------------------------------------------------
# C-05 / M-07 / M-08: carregamento lazy e validação do kernel DE440
# ---------------------------------------------------------------------------
def test_ephemeris_service_import_has_no_io_side_effects():
    """Importar o serviço não cria o Loader nem diretórios."""
    import app.ephemeris.service as service

    with (
        patch("skyfield.api.Loader", side_effect=AssertionError("Loader criado no import")),
        patch("os.makedirs", side_effect=AssertionError("mkdir no import")),
    ):
        # O código do módulo corre de novo numa entrada isolada de
        # ``sys.modules`` (mesmo efeito de deteção de I/O que um reload).
        # ``importlib.reload`` é proibido aqui: re-executaria o módulo no
        # lugar, criando objetos de classe novos que as referências já
        # ligadas noutros módulos (``routes``, ``tonight``, ``planner``) não
        # conhecem — testes posteriores passariam a criar exceções de uma
        # classe que os ``except`` não reconhecem (503 → 500) consoante a
        # ordem de execução da suite.
        spec = importlib.util.spec_from_file_location(
            "app.ephemeris.service_import_probe", service.__file__
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert module.DE440_KERNEL_FILENAME == "de440.bsp"


def test_ephemeris_missing_kernel_raises_without_download(tmp_path, monkeypatch):
    """Sem kernel local, get_planets falha de forma controlada e não descarrega."""
    import app.ephemeris.service as service

    monkeypatch.setattr(service, "DATA_PATH", str(tmp_path / "ephem"))
    service.reset_ephemeris_cache()
    try:
        with patch.object(service, "get_loader", side_effect=AssertionError("não abrir loader")):
            with pytest.raises(service.EphemerisDataUnavailable, match="não encontrado"):
                service.get_planets()
        assert not (tmp_path / "ephem" / "de440.bsp").exists()
    finally:
        service.reset_ephemeris_cache()


def test_de440_planet_keys_use_valid_barycenters():
    """Os nomes curtos dos planetas são traduzidos para chaves válidas do DE440."""
    import app.ephemeris.service as service

    assert service.PLANET_KEYS["mars"] == "mars barycenter"
    assert service.PLANET_KEYS["mercury"] == "mercury barycenter"
    assert "mars" not in service.REQUIRED_DE440_KEYS
    fake_planets = {"mars barycenter": object()}
    with patch("app.ephemeris.service.planets", fake_planets):
        body, kind = service.get_body_object("mars")
    assert body is fake_planets["mars barycenter"]
    assert kind == "planet"
    with pytest.raises(service.EphemerisDataUnavailable, match="Chaves em falta"):
        service.validate_de440_kernel({"sun": object()})


class _FakeKernel:
    def __init__(self, mapping):
        self._mapping = mapping

    def __getitem__(self, key):
        return self._mapping[key]

    def close(self):
        return None


class _FakeLoader:
    def __init__(self, data_dir, content=b"kernel", fail=None):
        self.data_dir = Path(data_dir)
        self.content = content
        self.fail = fail
        self.kernel = _FakeKernel({key: object() for key in _required_keys()})

    def download(self, url, filename=None):
        if self.fail:
            raise self.fail
        path = self.data_dir / (filename or "de440.bsp")
        path.write_bytes(self.content)
        return path

    def __call__(self, filename):
        return self.kernel


def _required_keys():
    import app.ephemeris.service as service

    return service.REQUIRED_DE440_KEYS


def test_update_de440_kernel_error_preserves_existing(tmp_path, monkeypatch):
    """Falha de descarregamento mantém o kernel antigo intacto e propaga o erro."""
    import app.ephemeris.service as service

    monkeypatch.setattr(service, "DATA_PATH", str(tmp_path))
    target = tmp_path / "de440.bsp"
    target.write_bytes(b"antigo")
    loader = _FakeLoader(tmp_path, fail=OSError("rede indisponível"))
    with pytest.raises(OSError, match="rede indisponível"):
        service.update_de440_kernel(loader)
    assert target.read_bytes() == b"antigo"
    assert not (tmp_path / "de440.bsp.download").exists()


def test_update_de440_kernel_invalid_file_is_rejected(tmp_path, monkeypatch):
    """Um ficheiro descarregado que não é SPICE válido não substitui o kernel."""
    import app.ephemeris.service as service

    monkeypatch.setattr(service, "DATA_PATH", str(tmp_path))
    monkeypatch.setattr("skyfield.jpllib.SpiceKernel", MagicMock(side_effect=ValueError("lixo")))
    target = tmp_path / "de440.bsp"
    target.write_bytes(b"antigo")
    with pytest.raises(service.EphemerisDataUnavailable, match="SPICE válido"):
        service.update_de440_kernel(_FakeLoader(tmp_path, content=b"lixo"))
    assert target.read_bytes() == b"antigo"


def test_update_de440_kernel_success_replaces_and_validates(tmp_path, monkeypatch):
    """Um kernel válido é instalado atomicamente e a cache é invalidada."""
    import app.ephemeris.service as service

    monkeypatch.setattr(service, "DATA_PATH", str(tmp_path))
    loader = _FakeLoader(tmp_path, content=b"novo kernel")
    monkeypatch.setattr("skyfield.jpllib.SpiceKernel", lambda path: loader.kernel)
    monkeypatch.setattr(service, "get_loader", lambda: loader)
    try:
        service.update_de440_kernel(loader)
        assert (tmp_path / "de440.bsp").read_bytes() == b"novo kernel"
    finally:
        service.reset_ephemeris_cache()


def test_update_ephemeris_endpoint_reports_validation_failure(app, client):
    """O endpoint devolve o erro do kernel sem o silenciar."""
    _create_user("ephem_fail", is_admin=True)
    _login(client, "ephem_fail")
    with (
        patch(
            "app.ephemeris.routes.update_de440_kernel",
            side_effect=RuntimeError("kernel inválido"),
        ),
        patch("app.ephemeris.routes.loader") as mock_loader,
        patch("app.ephemeris.routes.update_mpc_data", return_value=True),
    ):
        response = client.post("/ephemeris/update_ephemeris")
    assert response.status_code == 200
    data = response.get_json()
    assert data["results"]["ephem"] is False
    assert "kernel inválido" in data["errors"]["ephem"]
    assert mock_loader.download.called


# ---------------------------------------------------------------------------
# C-06 / A-07: ingestão copia para a galeria e apaga originais só após commit
# ---------------------------------------------------------------------------
def test_ingest_seestar_copies_to_gallery_and_removes_original(app, tmp_path):
    user = _create_user("ingest_ok")
    source_dir = tmp_path / "seestar"
    source_dir.mkdir()
    original = source_dir / "M42.jpg"
    original.write_bytes(b"imagem")
    upload_dir = tmp_path / "uploads" / "gallery"

    count = ingest_seestar_folder(str(source_dir), user.id, upload_dir=upload_dir)

    assert count == 1
    image = GalleryImage.query.filter_by(user_id=user.id).one()
    destination = Path(image.filepath)
    assert destination == upload_dir / "M42.jpg"
    assert destination.read_bytes() == b"imagem"
    assert not original.exists()


def test_ingest_seestar_rollback_preserves_original(app, tmp_path):
    user = _create_user("ingest_fail")
    source_dir = tmp_path / "seestar"
    source_dir.mkdir()
    original = source_dir / "NGC7000.jpg"
    original.write_bytes(b"imagem")
    upload_dir = tmp_path / "uploads" / "gallery"

    with patch("app.gallery.ingest.db.session.commit", side_effect=RuntimeError("falha BD")):
        with pytest.raises(RuntimeError, match="falha BD"):
            ingest_seestar_folder(str(source_dir), user.id, upload_dir=upload_dir)

    assert original.exists()
    assert not (upload_dir / "NGC7000.jpg").exists()
    assert GalleryImage.query.filter_by(user_id=user.id).count() == 0


def test_seestar_usb_failed_commit_keeps_originals(app, tmp_path):
    user = _create_user("usb_fail")
    mount = tmp_path / "mount"
    mount.mkdir()
    original = mount / "M31.jpg"
    original.write_bytes(b"foto")
    upload_dir = tmp_path / "gallery"
    upload_dir.mkdir()

    # Falha apenas no commit do lote da USB (1.ª chamada); os commits
    # subsequentes (ex.: persistência do estado do job) passam em frente.
    calls = {"n": 0}

    def flaky_commit():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("falha commit")
        # db.session() devolve a Session real do contexto corrente.
        return db.session().commit()

    with (
        patch("app.backup.routes.detect_seestar_usb", return_value=(str(mount), False)),
        patch("app.backup.routes.get_gallery_upload_dir", return_value=upload_dir),
        patch("app.backup.routes.db.session.commit", side_effect=flaky_commit),
    ):
        run_seestar_usb_task(app.app_context(), user.id)

    assert original.exists()
    assert not (upload_dir / "M31.jpg").exists()
    assert GalleryImage.query.filter_by(user_id=user.id).count() == 0
    assert "Falha interna" in get_seestar_usb_status()["last_result"]


def test_seestar_usb_success_copies_then_deletes(app, tmp_path):
    user = _create_user("usb_ok")
    mount = tmp_path / "mount"
    mount.mkdir()
    original = mount / "M45.jpg"
    original.write_bytes(b"foto")
    upload_dir = tmp_path / "gallery"
    upload_dir.mkdir()

    with (
        patch("app.backup.routes.detect_seestar_usb", return_value=(str(mount), False)),
        patch("app.backup.routes.get_gallery_upload_dir", return_value=upload_dir),
    ):
        run_seestar_usb_task(app.app_context(), user.id)

    image = GalleryImage.query.filter_by(user_id=user.id).one()
    assert Path(image.filepath) == upload_dir / "M45.jpg"
    assert Path(image.filepath).read_bytes() == b"foto"
    assert not original.exists()


def test_gallery_serve_image_checks_owner(app, client, tmp_path):
    owner = _create_user("gallery_owner")
    _create_user("gallery_intruder")
    upload_dir = tmp_path / "gallery"
    upload_dir.mkdir()
    content = upload_dir / "lua.jpg"
    content.write_bytes(b"bytes-da-imagem")
    image = GalleryImage(
        filename="lua.jpg",
        title="Lua",
        filepath=str(content),
        user_id=owner.id,
    )
    db.session.add(image)
    db.session.commit()

    _login(client, "gallery_owner")
    with patch("app.gallery.routes.get_gallery_upload_dir", return_value=upload_dir):
        response = client.get(f"/gallery/image/{image.id}")
    assert response.status_code == 200
    assert response.data == b"bytes-da-imagem"

    client.get("/auth/logout")
    _login(client, "gallery_intruder")
    with patch("app.gallery.routes.get_gallery_upload_dir", return_value=upload_dir):
        response = client.get(f"/gallery/image/{image.id}")
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# C-04 / A-05: administração, validação de caminhos e configuração dinâmica
# ---------------------------------------------------------------------------
def test_non_admin_cannot_change_global_config(app, client, tmp_path):
    _create_user("normal_user", is_admin=False)
    _login(client, "normal_user")
    directory = tmp_path / "seestar"
    directory.mkdir()

    response = client.post("/config/", data={"seestar_path": str(directory)}, follow_redirects=True)
    assert response.status_code == 200
    assert SystemSetting.query.filter_by(key="SEESTAR_IMPORT_PATH").first() is None


def test_admin_global_config_validates_and_persists(app, client, tmp_path):
    admin = _create_user("admin_user", is_admin=True)
    assert admin.is_admin is True
    _login(client, "admin_user")
    valid_dir = tmp_path / "seestar"
    valid_dir.mkdir()

    invalid = client.post(
        "/config/",
        data={"seestar_path": str(valid_dir / ".." / "fora")},
        follow_redirects=True,
    )
    assert invalid.status_code == 200
    assert "não pode conter segmentos" in invalid.get_data(as_text=True)
    assert SystemSetting.query.filter_by(key="SEESTAR_IMPORT_PATH").first() is None

    valid = client.post("/config/", data={"seestar_path": str(valid_dir)}, follow_redirects=True)
    assert valid.status_code == 200
    config = SystemSetting.query.filter_by(key="SEESTAR_IMPORT_PATH").first()
    assert config is not None
    assert config.value == str(valid_dir.resolve())


def test_config_runtime_reads_database_not_stale_worker_cache(app, tmp_path):
    old_dir = tmp_path / "old"
    new_dir = tmp_path / "new"
    old_dir.mkdir()
    new_dir.mkdir()
    app.config["GALLERY_UPLOAD_FOLDER"] = str(old_dir)
    db.session.add(SystemSetting(key="GALLERY_UPLOAD_FOLDER", value=str(new_dir)))
    db.session.commit()

    assert get_runtime_config("GALLERY_UPLOAD_FOLDER") == str(new_dir)
    assert get_gallery_upload_dir() == new_dir.resolve()


def test_location_timezone_is_validated_and_saved(app, client):
    _create_user("tz_user")
    _login(client, "tz_user")

    invalid = client.post(
        "/config/",
        data={
            "loc_name": "Base Marciana",
            "lat": "10",
            "lon": "20",
            "elev": "5",
            "loc_timezone": "Marte/Olympus",
        },
        follow_redirects=True,
    )
    assert invalid.status_code == 200
    assert "Fuso horário IANA inválido" in invalid.get_data(as_text=True)
    assert Location.query.filter_by(name="Base Marciana").first() is None

    valid = client.post(
        "/config/",
        data={
            "loc_name": "Nova Iorque",
            "lat": "40.7128",
            "lon": "-74.0060",
            "elev": "10",
            "loc_timezone": "America/New_York",
        },
        follow_redirects=True,
    )
    assert valid.status_code == 200
    location = Location.query.filter_by(name="Nova Iorque").one()
    assert location.timezone == "America/New_York"


# ---------------------------------------------------------------------------
# A-02: coordenadas do pedido e frames geocêntricos
# ---------------------------------------------------------------------------
def test_ephemeris_calculate_uses_request_coordinates(app, client):
    _create_user("coord_user")
    _login(client, "coord_user")
    body = MagicMock()
    observer = MagicMock()
    astrometric = MagicMock()
    alt = MagicMock()
    alt.degrees = 30.0
    distance = MagicMock()
    distance.au = 1.2
    ra = MagicMock()
    ra.hours = 5.0
    dec = MagicMock()
    dec.degrees = 10.0
    observer.at().observe.return_value = astrometric
    astrometric.apparent().altaz.return_value = (alt, alt, distance)
    astrometric.apparent().radec.return_value = (ra, dec, None)

    with (
        patch("app.ephemeris.routes.get_body_object", return_value=(body, "planet")),
        patch("app.ephemeris.routes.earth") as mock_earth,
        patch("app.ephemeris.routes.ts"),
        patch("app.ephemeris.routes.wgs84.latlon") as mock_latlon,
    ):
        mock_earth.__add__.return_value = observer
        mock_latlon.return_value = MagicMock()
        response = client.post(
            "/ephemeris/calculate",
            json={
                "target": "mars",
                "lat": 12.5,
                "lon": -45.25,
                "elevation": 123.4,
                "date": "2026-06-28",
            },
        )

    assert response.status_code == 200
    mock_latlon.assert_called_once_with(
        latitude_degrees=12.5, longitude_degrees=-45.25, elevation_m=123.4
    )


def test_ephemeris_calculate_rejects_invalid_coordinates(app, client):
    _create_user("coord_bad")
    _login(client, "coord_bad")
    response = client.post(
        "/ephemeris/calculate", json={"target": "mars", "lat": 120.0, "lon": 0.0}
    )
    assert response.status_code == 400
    assert "latitude" in response.get_json()["message"]


def test_iss_distance_geocentric_frame_numeric():
    """A distância usa a posição geocêntrica do corpo (baricêntrica - Terra)."""

    class FakeVector:
        def __init__(self, position):
            self._position = position

        def at(self, _time):
            return SimpleNamespace(position=SimpleNamespace(au=self._position))

    from app.ephemeris.service import calculate_iss_distance_au

    iss = FakeVector([1.0, 2.0, 3.0])
    body = FakeVector([10.5, 20.5, 30.5])
    earth = FakeVector([10.0, 20.0, 30.0])
    expected = math.sqrt(0.5**2 + 1.5**2 + 2.5**2)
    assert calculate_iss_distance_au(iss, body, object(), earth) == pytest.approx(expected)


KERNEL_PATH = Path(__file__).resolve().parent.parent / "instance" / "ephem_data" / "de440.bsp"


@pytest.mark.skipif(not KERNEL_PATH.is_file(), reason="Kernel local de440.bsp indisponível")
def test_numeric_skyfield_mars_barycenter_and_iss_distance():
    """Valida com o kernel real que Marte é geocêntrico e a ISS difere pouco da Terra."""
    from skyfield.api import EarthSatellite

    from app.ephemeris.service import calculate_iss_distance_au, get_planets, get_ts

    ts = get_ts()
    planets = get_planets()
    earth = planets["earth"]
    mars = planets["mars barycenter"]
    t = ts.utc(2026, 7, 19, 12)

    mars_geocentric = (mars - earth).at(t).position.au
    manual = mars.at(t).position.au - earth.at(t).position.au
    assert max(abs(float(a - b)) for a, b in zip(mars_geocentric, manual, strict=False)) < 1e-12
    earth_mars_distance = math.sqrt(sum(float(component) ** 2 for component in mars_geocentric))
    assert 0.3 < earth_mars_distance < 3.0

    line1 = "1 25544U 98067A   26200.50000000  .00016717  00000-0  10270-3 0  9005"
    line2 = "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537"
    iss = EarthSatellite(line1, line2, "ISS", ts)
    distance = calculate_iss_distance_au(iss, mars, t, earth)
    assert abs(distance - earth_mars_distance) < 0.001


# ---------------------------------------------------------------------------
# A-08: timezone IANA, armazenamento UTC e conversão para exibição
# ---------------------------------------------------------------------------
def test_timezone_utilities_validate_and_convert():
    with pytest.raises(ValueError, match="IANA inválido"):
        validate_timezone_name("Planeta/Invalido")
    assert validate_timezone_name("") == "Europe/Lisbon"

    ny = ZoneInfo("America/New_York")
    local_input = datetime(2026, 1, 15, 20, 0)
    utc_naive = local_input_to_utc_naive(local_input, ny)
    assert utc_naive == datetime(2026, 1, 16, 1, 0)
    assert to_local_time(utc_naive, ny) == datetime(2026, 1, 15, 20, 0, tzinfo=ny)
    assert format_local_datetime(utc_naive, ny) == "2026-01-15 20:00"


def test_get_zoneinfo_invalido_recorre_a_lisboa():
    """Um fuso inexistente não rebenta: get_zoneinfo recorre a Europe/Lisbon."""
    assert get_zoneinfo("Planeta/Invalido").key == "Europe/Lisbon"
    assert get_zoneinfo(None).key == "Europe/Lisbon"
    assert get_zoneinfo("").key == "Europe/Lisbon"
    assert get_zoneinfo("America/New_York").key == "America/New_York"


def test_observation_stores_utc_and_displays_local(app, client):
    user = _create_user("obs_timezone", timezone_name="America/New_York")
    _login(client, "obs_timezone")

    response = client.post(
        "/observations/add",
        data={
            "target": "Saturno",
            "notes": "Teste de fuso",
            "observed_at": "2026-01-15T20:00",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    observation = Observation.query.filter_by(user_id=user.id).one()
    assert observation.observed_at == datetime(2026, 1, 16, 1, 0)

    listed = client.get("/observations/")
    assert "2026-01-15 20:00" in listed.get_data(as_text=True)


def test_weather_stores_utc_and_returns_location_local_time(app, client):
    user = _create_user("weather_tz", timezone_name="Asia/Tokyo")
    _login(client, "weather_tz")
    now_utc = datetime.now(UTC)
    future_utc = (now_utc + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
    future_text = future_utc.strftime("%Y-%m-%dT%H:00")
    expected_local = future_utc.astimezone(ZoneInfo("Asia/Tokyo")).strftime("%H:%M")

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "hourly": {
            "time": [future_text],
            "temperature_2m": [18.0],
            "relative_humidity_2m": [70],
            "pressure_msl": [1015.0],
            "dew_point_2m": [12.0],
            "wind_speed_10m": [8.0],
            "cloud_cover": [5],
        }
    }

    with patch("app.weather.routes.safe_get", return_value=mock_response) as mock_get:
        response = client.get(f"/weather/api_data?location_id={user.default_location_id}")

    assert response.status_code == 200
    mock_get.assert_called_once()
    assert mock_get.call_args.kwargs["params"]["timezone"] == "UTC"
    data = response.get_json()
    assert data["timezone"] == "Asia/Tokyo"
    assert data["forecast"][0]["time"] == expected_local
    stored = SystemSetting.query.filter_by(key="WEATHER_LAST_UPDATE").one()
    stored_dt = datetime.fromisoformat(stored.value)
    assert stored_dt.tzinfo is not None
    assert stored_dt.utcoffset() == timedelta(0)


def test_planner_chart_labels_use_location_timezone(app, client):
    _create_user("planner_tz", timezone_name="America/New_York")
    _login(client, "planner_tz")

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = cls(2026, 1, 15, 1, 30, tzinfo=UTC)
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)

    mock_loc = SimpleNamespace(
        latitude=40.0,
        longitude=-8.0,
        timezone="America/New_York",
    )
    alt = MagicMock()
    alt.degrees = 30.0
    observer = MagicMock()
    observer.at().observe().apparent().altaz.return_value = (alt, alt, None)

    with (
        patch("app.planner.routes.LocationService.get_current_location", return_value=mock_loc),
        patch("app.planner.routes.earth") as mock_earth,
        patch("app.planner.routes.ts"),
        patch("app.planner.routes.datetime", FixedDatetime),
    ):
        mock_earth.__add__.return_value = observer
        response = client.get("/planner/chart/Polaris")

    assert response.status_code == 200
    data = response.get_json()
    assert data["labels"][0] == "20:30"
    assert data["labels"][-1] == "08:30"
    assert len(data["labels"]) == 13


# ---------------------------------------------------------------------------
# M-06: upload_status/backup_status atualizados após Fase B verificada (lsjson)
# ---------------------------------------------------------------------------
def _fake_rclone_run(lsjson_entries, copy_rc=0):
    """Simula ``rclone copy`` + ``rclone lsjson`` para a Fase B do pipeline."""
    payload = json.dumps(lsjson_entries)

    def fake_run(cmd, **kwargs):
        if cmd[1] == "copy":
            return SimpleNamespace(returncode=copy_rc, stderr="erro simulado", stdout="")
        return SimpleNamespace(returncode=0, stderr="", stdout=payload)

    return fake_run


def test_rclone_success_marks_only_backed_up_images(app, tmp_path):
    user = _create_user("backup_ok")
    upload_dir = tmp_path / "gallery"
    upload_dir.mkdir()
    inside_file = upload_dir / "dentro.jpg"
    outside_file = tmp_path / "fora.jpg"
    inside_file.write_bytes(b"a")
    outside_file.write_bytes(b"b")
    inside = GalleryImage(
        filename="dentro.jpg",
        filepath=str(inside_file),
        user_id=user.id,
        backup_status=False,
        file_size=1,
        upload_status="pending",
    )
    outside = GalleryImage(
        filename="fora.jpg",
        filepath=str(outside_file),
        user_id=user.id,
        backup_status=False,
        file_size=1,
        upload_status="pending",
    )
    db.session.add_all([inside, outside])
    db.session.commit()

    app.config["RCLONE_REMOTE"] = "onedrive:destino"
    app.config["RCLONE_PATH"] = str(upload_dir)

    fake_run = _fake_rclone_run([{"Name": "dentro.jpg", "Size": 1, "IsDir": False}])
    with patch("app.backup.sync.subprocess.run", side_effect=fake_run):
        run_rclone_task(app.app_context(), "ui", user.id)

    stored_inside = db.session.get(GalleryImage, inside.id)
    stored_outside = db.session.get(GalleryImage, outside.id)
    assert stored_inside is not None and stored_inside.backup_status is True
    assert stored_inside.upload_status == "uploaded"
    assert stored_inside.verified_at is not None
    # O ficheiro fora de RCLONE_PATH nunca é marcado (só há verificação remota).
    assert stored_outside is not None and stored_outside.backup_status is False
    assert stored_outside.upload_status == "pending"
    status = get_backup_status()
    assert status["running"] is False
    assert "Sucesso" in status["last_result"]


def test_rclone_failure_and_timeout_do_not_mark_backup(app, tmp_path):
    user = _create_user("backup_fail")
    upload_dir = tmp_path / "gallery"
    upload_dir.mkdir()
    file_path = upload_dir / "a.jpg"
    file_path.write_bytes(b"a")
    image = GalleryImage(
        filename="a.jpg",
        filepath=str(file_path),
        user_id=user.id,
        backup_status=False,
        file_size=1,
        upload_status="pending",
    )
    db.session.add(image)
    db.session.commit()

    app.config["RCLONE_REMOTE"] = "onedrive:destino"
    app.config["RCLONE_PATH"] = str(upload_dir)

    failed = SimpleNamespace(returncode=1, stderr="erro de rede", stdout="")
    with patch("app.backup.sync.subprocess.run", return_value=failed):
        run_rclone_task(app.app_context(), "ui", user.id)
    stored_image = db.session.get(GalleryImage, image.id)
    assert stored_image is not None and stored_image.backup_status is False
    assert stored_image.upload_status == "pending"
    assert "Erro" in get_backup_status()["last_result"]

    with patch(
        "app.backup.sync.subprocess.run",
        side_effect=subprocess.TimeoutExpired(["rclone"], 3600),
    ):
        run_rclone_task(app.app_context(), "ui", user.id)
    stored_image = db.session.get(GalleryImage, image.id)
    assert stored_image is not None and stored_image.backup_status is False
    assert "tempo limite" in get_backup_status()["last_result"]


# ---------------------------------------------------------------------------
# M-01: parser WCS com astropy.wcs e testes de orientação/FOV
# ---------------------------------------------------------------------------
def test_parse_wcs_file_with_astropy_supports_fixed_and_text_cards(tmp_path):
    fixed = b"".join(
        line.ljust(80, b" ")
        for line in (
            b"SIMPLE  =                    T",
            b"BITPIX  =                  -64",
            b"NAXIS   =                    2",
            b"NAXIS1  =                 2000",
            b"NAXIS2  =                 1500",
            b"CRVAL1  =           13.5015690",
            b"CRVAL2  =            8.5020110",
            b"CTYPE1  = 'RA---TAN'",
            b"CTYPE2  = 'DEC--TAN'",
            b"END",
        )
    )
    fixed_path = tmp_path / "fixed.wcs"
    fixed_path.write_bytes(fixed)
    parsed = AstapPlateSolver.parse_wcs_file(str(fixed_path))
    assert parsed["CRVAL1"] == pytest.approx(13.501569)
    assert parsed["CRVAL2"] == pytest.approx(8.502011)
    assert parsed["CTYPE1"] == "RA---TAN"
    assert "_parse_error" not in parsed

    text_path = tmp_path / "text.wcs"
    text_path.write_text("CRVAL1  = 13.5\nCRVAL2  = 8.5\nCTYPE1  = 'RA---TAN'\nEND\n")
    parsed_text = AstapPlateSolver.parse_wcs_file(str(text_path))
    assert parsed_text["CRVAL1"] == pytest.approx(13.5)
    assert parsed_text["CRVAL2"] == pytest.approx(8.5)


def test_extract_wcs_orientation_and_fov_with_astropy():
    base = {
        "CRVAL1": 180.0,
        "CRVAL2": 0.0,
        "NAXIS1": 1000,
        "NAXIS2": 800,
        "CTYPE1": "RA---TAN",
        "CTYPE2": "DEC--TAN",
    }
    north_up = {
        **base,
        "CD1_1": -0.001,
        "CD1_2": 0.0,
        "CD2_1": 0.0,
        "CD2_2": 0.001,
    }
    north = AstapPlateSolver.extract_solution_from_wcs(north_up)
    assert north["orientation_deg"] == pytest.approx(0.0, abs=0.01)
    assert north["scale_arcsec_per_pixel"] == pytest.approx(3.6, rel=1e-4)
    assert north["fov_width_deg"] == pytest.approx(1.0, abs=1e-4)
    assert north["fov_height_deg"] == pytest.approx(0.8, abs=1e-4)

    theta = math.radians(30.0)
    scale = 0.001
    rotated = {
        **base,
        "CD1_1": -scale * math.cos(theta),
        "CD1_2": -scale * math.sin(theta),
        "CD2_1": -scale * math.sin(theta),
        "CD2_2": scale * math.cos(theta),
    }
    rotated_sol = AstapPlateSolver.extract_solution_from_wcs(rotated)
    assert rotated_sol["orientation_deg"] == pytest.approx(330.0, abs=0.01)
    assert rotated_sol["fov_width_deg"] == pytest.approx(1.0, abs=1e-4)

    crota = {
        **base,
        "CDELT1": -0.001,
        "CDELT2": 0.001,
        "CROTA2": 30,
    }
    crota_sol = AstapPlateSolver.extract_solution_from_wcs(crota)
    assert crota_sol["orientation_deg"] == pytest.approx(330.0, abs=0.01)
    assert crota_sol["scale_arcsec_per_pixel"] == pytest.approx(3.6, rel=1e-4)

    rectangular = {
        **base,
        "NAXIS1": 1000,
        "NAXIS2": 1000,
        "CD1_1": -0.5 / 3600.0,
        "CD1_2": 0.0,
        "CD2_1": 0.0,
        "CD2_2": 1.0 / 3600.0,
    }
    rect_sol = AstapPlateSolver.extract_solution_from_wcs(rectangular)
    assert rect_sol["scale_arcsec_per_pixel"] == pytest.approx(0.75, rel=1e-4)
    assert rect_sol["fov_width_deg"] == pytest.approx(1000 * 0.5 / 3600.0, rel=1e-4)
    assert rect_sol["fov_height_deg"] == pytest.approx(1000 * 1.0 / 3600.0, rel=1e-4)
