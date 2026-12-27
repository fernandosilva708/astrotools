# SPDX-License-Identifier: GPL-2.0-only
import json
import re
from unittest.mock import patch

from app import db
from app.models import GalleryImage, Location, Observation, User


def _fake_tonight() -> dict:
    """Payload mínimo idêntico à estrutura de ``build_tonight`` para testes."""
    return {
        "version": 1,
        "generated_at": "2026-12-22T20:00:00+00:00",
        "location": {"name": "Observatório Porto", "lat": 41.1579, "lon": -8.6291},
        "dark": {"start": "18:54", "end": "06:16", "hours": 11.36, "countdown_minutes": 90},
        "sun": {"sunrise": "07:56", "sunset": "17:13"},
        "moon": {
            "phase_name": "Gibosa Minguante",
            "illumination": 98,
            "age_days": 17.7,
            "rise": "—",
            "set": "—",
            "up_during_dark": True,
        },
        "verdict": {
            "level": "green",
            "label": "Noite propícia",
            "reasons": ["11.4 horas de escuridão astronómica."],
        },
        "weather": {
            "hourly": [
                {
                    "time": "21:00",
                    "clouds": 10,
                    "temp": "8°C",
                    "humidity": "70%",
                    "wind": "12 km/h",
                    "seeing": "Bom",
                    "transparency": "Excelente",
                    "seeing_key": "seeing_good",
                    "transparency_key": "transparency_excellent",
                }
            ],
            "avg_clouds": 20,
            "status": "Céu propício",
            "status_key": "weather_status_favorable",
            "source": "Open-Meteo",
        },
        "targets": [
            {
                "name": "M42",
                "is_planet": False,
                "magnitude": 4.0,
                "size_arcmin": 85.0,
                "class": "olho_nu",
                "photographable": True,
                "alt_now": 45.0,
                "az_now": 180.0,
                "max_alt": 60.0,
                "culmination": "23:30",
                "chart": [[0, 30.0], [15, 45.0], [30, 60.0]],
                "photographed": True,
            }
        ],
        "iss_passes": [
            {
                "start": "01:33",
                "end": "01:38",
                "max_alt": 16.4,
                "max_magnitude": -0.7,
                "direction": "S → E",
                "duration_min": 4,
            }
        ],
        "events": [{"type": "chuva_meteoros", "name": "Úrsidas", "peak": "22 Dez", "zhr": 10}],
        "messier_progress": {"photographed": 5, "total": 110, "pct": 4.5},
    }


def _make_user_with_location(app) -> None:
    with app.app_context():
        u = User(username="dash_user", email="dash@example.com")
        u.set_password("pass123")
        db.session.add(u)
        db.session.commit()

        loc = Location(
            name="Observatório Porto",
            latitude=41.1579,
            longitude=-8.6291,
            elevation=83.0,
            user_id=u.id,
        )
        db.session.add(loc)
        db.session.commit()
        u.default_location_id = loc.id

        img = GalleryImage(
            filename="lua.png", title="Lua Crescente", filepath="/tmp/lua.png", user_id=u.id
        )
        obs = Observation(target="Jupiter", user_id=u.id)
        db.session.add_all([img, obs])
        db.session.commit()


def test_dashboard_requires_login(client):
    """Testa se o acesso ao dashboard exige autenticação prévia."""
    resp = client.get("/")
    assert resp.status_code == 302
    assert "/auth/login" in resp.headers.get("Location", "")


def test_dashboard_authenticated_content(client, app):
    """Testa o carregamento dos resumos de dados e localização no dashboard."""
    _make_user_with_location(app)
    client.post("/auth/login", data={"username": "dash_user", "password": "pass123"})

    with patch("app.tonight.service.build_tonight", return_value=_fake_tonight()):
        resp = client.get("/")
    assert resp.status_code == 200
    assert b"Lua Crescente" in resp.data
    assert b"Jupiter" in resp.data


def test_dashboard_recent_images_named_tuples(client, app):
    """As miniaturas recentes renderizam via named tuples (id/título/ficheiro).

    O painel passou a consultar apenas ``id/title/filename`` (evita carregar
    ``description``); o teste confirma que o título aparece, que a imagem sem
    título recorre ao nome do ficheiro e que os links usam o id correcto.
    """
    _make_user_with_location(app)
    with app.app_context():
        u = User.query.filter_by(username="dash_user").first()
        assert u is not None
        db.session.add(
            GalleryImage(
                filename="sem_titulo.fits",
                title=None,
                filepath="/tmp/sem_titulo.fits",
                user_id=u.id,
            )
        )
        db.session.commit()
    client.post("/auth/login", data={"username": "dash_user", "password": "pass123"})

    with patch("app.tonight.service.build_tonight", return_value=_fake_tonight()):
        resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    # Título presente e fallback para o ficheiro quando o título é None.
    assert "Lua Crescente" in html
    assert "sem_titulo.fits" in html
    # Os links das miniaturas apontam para /gallery/details/<id> (named tuple.id).
    assert re.search(r"/gallery/details/\d+", html)


def test_dashboard_renders_i18n_verdict_and_moon(client, app):
    """Veredicto/fase lunar em formato i18n renderizam data-i18n com fallback PT.

    Garante o novo formato do painel: razões como dicts ``{text, key, vars}``
    produzem ``data-i18n``/``data-i18n-vars`` bem formados (aspas simples, JSON
    válido) mantendo o texto PT visível sem JS; caches antigos (strings) não
    regressam porque o payload aqui reflete o ``build_tonight`` atual.
    """
    _make_user_with_location(app)
    client.post("/auth/login", data={"username": "dash_user", "password": "pass123"})

    payload = _fake_tonight()
    payload["moon"]["phase_key"] = "moon_phase_waning_gibbous"
    payload["verdict"] = {
        "level": "green",
        "label": "Noite propícia",
        "label_key": "tonight_verdict_green",
        "reasons": [
            {
                "text": "8.0 horas de escuridão astronómica (Sol < −18°).",
                "key": "tonight_reason_dark_hours",
                "vars": {"hours": "8.0"},
            }
        ],
    }

    with patch("app.tonight.service.build_tonight", return_value=payload):
        resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'data-i18n="tonight_verdict_green"' in html
    assert 'data-i18n="tonight_reason_dark_hours"' in html
    assert 'data-i18n="moon_phase_waning_gibbous"' in html
    # aria-label do gráfico de altitude traduzível, com o nome do alvo em vars.
    assert 'data-i18n-aria-label="dash_chart_aria"' in html
    assert '{"name": "M42"}' in html
    # Rótulos meteorológicos traduzíveis (seeing/transparência/estado).
    assert 'data-i18n="seeing_good"' in html
    assert 'data-i18n="transparency_excellent"' in html
    assert 'data-i18n="weather_status_favorable"' in html
    # Fallback PT visível sem JS.
    assert "Noite propícia" in html
    assert "Gibosa Minguante" in html
    # data-i18n-vars é JSON válido dentro de aspas simples (regressão de
    # quoting); podem existir outros atributos (flashes), daí findall.
    vars_list = [json.loads(m) for m in re.findall(r"data-i18n-vars='([^']+)'", html)]
    assert {"hours": "8.0"} in vars_list


def test_dashboard_legacy_weather_cache_without_keys(client, app):
    """Cache antigo sem as chaves i18n não quebra; rótulos PT ficam visíveis.

    O template só emite ``data-i18n`` quando a chave existe; sem ela (cache
    gerado antes de ``seeing_key``/``status_key``) o rótulo PT é mostrado tal
    qual, sem atributo de tradução.
    """
    _make_user_with_location(app)
    client.post("/auth/login", data={"username": "dash_user", "password": "pass123"})

    payload = _fake_tonight()
    # Simula cache antigo: remove as chaves i18n dos rótulos meteorológicos.
    for row in payload["weather"]["hourly"]:
        row.pop("seeing_key", None)
        row.pop("transparency_key", None)
    payload["weather"].pop("status_key", None)

    with patch("app.tonight.service.build_tonight", return_value=payload):
        resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    # Rótulos PT continuam visíveis...
    assert "Bom" in html
    assert "Excelente" in html
    assert "Céu propício" in html
    # ...mas sem atributos de tradução para esses rótulos.
    assert 'data-i18n="seeing_good"' not in html
    assert 'data-i18n="transparency_excellent"' not in html
    assert 'data-i18n="weather_status_favorable"' not in html


def test_dashboard_tonight_panel(client, app):
    """O painel 'Esta Noite' apresenta veredicto, janela escura, Lua e alvos."""
    _make_user_with_location(app)
    client.post("/auth/login", data={"username": "dash_user", "password": "pass123"})

    with patch("app.tonight.service.build_tonight", return_value=_fake_tonight()):
        resp = client.get("/")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert "Esta Noite" in body
    assert "Noite propícia" in body
    assert "18:54" in body  # início da janela escura
    assert "Gibosa Minguante" in body
    assert "M42" in body
    assert "Úrsidas" in body
    assert "5/110" in body


def test_dashboard_tonight_error_fallback(client, app):
    """Sem dados de efemérides o dashboard mostra mensagem de erro, não rebenta."""
    _make_user_with_location(app)
    client.post("/auth/login", data={"username": "dash_user", "password": "pass123"})

    with patch("app.tonight.service.build_tonight", side_effect=RuntimeError("boom")):
        resp = client.get("/")
    assert resp.status_code == 200
    assert "Não foi possível calcular" in resp.data.decode()


def test_dashboard_tonight_kernel_indisponivel(client, app):
    """A falta do kernel DE440 mostra a mensagem específica de efemérides."""
    # Importada do módulo sob teste (a referência ligada no import): garante
    # que a exceção lançada é a mesma que o ``except`` da rota apanha.
    from app.dashboard.routes import EphemerisDataUnavailable

    _make_user_with_location(app)
    client.post("/auth/login", data={"username": "dash_user", "password": "pass123"})

    with patch(
        "app.tonight.service.build_tonight",
        side_effect=EphemerisDataUnavailable("kernel DE440 indisponível"),
    ):
        resp = client.get("/")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert "kernel DE440" in body
    assert "Não foi possível calcular" not in body


def test_dashboard_admin_health_falha_nao_quebra(client, app):
    """Se o relatório de saúde falhar, o admin continua a ver o dashboard."""
    with app.app_context():
        u = User(username="dash_admin", email="dash_admin@example.com", is_admin=True)
        u.set_password("pass123")
        db.session.add(u)
        db.session.commit()
    client.post("/auth/login", data={"username": "dash_admin", "password": "pass123"})

    with (
        patch("app.tonight.service.build_tonight", return_value=_fake_tonight()),
        patch("app.health.service.build_health_report", side_effect=RuntimeError("boom")),
    ):
        resp = client.get("/")
    assert resp.status_code == 200
    body = resp.data.decode()
    # O cartão de saúde simplesmente não é apresentado.
    assert "Noite propícia" in body


def test_dashboard_moon_calendar_renders(client, app):
    """O cartão da Lua mostra o calendário lunar quando o payload o traz."""
    _make_user_with_location(app)
    client.post("/auth/login", data={"username": "dash_user", "password": "pass123"})

    payload = _fake_tonight()
    payload["moon"]["next_phases"] = [
        {"phase_name": "Lua Cheia", "phase_key": "moon_phase_full", "when": "03/01 06:03"},
        {
            "phase_name": "Quarto Minguante",
            "phase_key": "moon_phase_last_quarter",
            "when": "10/01 12:44",
        },
    ]

    with patch("app.tonight.service.build_tonight", return_value=payload):
        resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'data-i18n="dash_moon_calendar"' in html
    assert "Calendário lunar:" in html
    # Nomes das fases traduzíveis no cliente, com fallback PT visível.
    assert 'data-i18n="moon_phase_full"' in html
    assert "Lua Cheia" in html
    assert "03/01 06:03" in html
    assert "10/01 12:44" in html


def test_dashboard_moon_calendar_omitido_sem_campo(client, app):
    """Cache antigo sem ``next_phases``: o bloco é omitido sem rebentar."""
    _make_user_with_location(app)
    client.post("/auth/login", data={"username": "dash_user", "password": "pass123"})

    payload = _fake_tonight()
    payload["moon"].pop("next_phases", None)

    with patch("app.tonight.service.build_tonight", return_value=payload):
        resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'data-i18n="dash_moon_calendar"' not in html
