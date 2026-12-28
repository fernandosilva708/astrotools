# SPDX-License-Identifier: GPL-2.0-only
"""Testes das funções puras do serviço 'Esta Noite' (sem rede nem efemérides)."""

from datetime import UTC, datetime

import pytest

from app.tonight.service import (
    _active_meteor_showers,
    _compass,
    _iss_magnitude,
    _moon_phase_name,
    _verdict,
)


def test_compass_points():
    assert _compass(0) == "N"
    assert _compass(45) == "NE"
    assert _compass(90) == "E"
    assert _compass(180) == "S"
    assert _compass(270) == "O"
    assert _compass(359) == "N"


def test_iss_magnitude_scales_with_distance():
    # Mais perto => mais brilhante (magnitude menor).
    assert _iss_magnitude(400) == -3.0
    near = _iss_magnitude(400)
    far = _iss_magnitude(800)
    assert near is not None and far is not None
    assert far > near
    assert _iss_magnitude(None) is None
    assert _iss_magnitude(0) is None


def test_moon_phase_names():
    assert _moon_phase_name(0.5) == "Lua Nova"
    assert _moon_phase_name(7.4) == "Quarto Crescente"
    assert _moon_phase_name(14.8) == "Lua Cheia"
    assert _moon_phase_name(22.0) == "Quarto Minguante"
    assert _moon_phase_name(29.0) == "Lua Nova"


def test_verdict_no_darkness_is_red():
    dark = {"start": None, "end": None, "hours": 0.0}
    verdict = _verdict(dark, {"avg_clouds": None}, {"illumination": None, "up_during_dark": False})
    assert verdict["level"] == "red"
    assert "Sem escuridão" in verdict["label"]
    assert verdict["label_key"] == "tonight_label_no_dark"
    assert verdict["reasons"][0]["key"] == "tonight_reason_no_dark_window"


def test_verdict_clear_sky_is_green():
    dark = {"start": "a", "end": "b", "hours": 10.0}
    verdict = _verdict(dark, {"avg_clouds": 10}, {"illumination": 20, "up_during_dark": False})
    assert verdict["level"] == "green"


def test_verdict_cloudy_is_red():
    dark = {"start": "a", "end": "b", "hours": 10.0}
    verdict = _verdict(dark, {"avg_clouds": 90}, {"illumination": 20, "up_during_dark": False})
    assert verdict["level"] == "red"


def test_verdict_full_moon_up_demotes_green():
    dark = {"start": "a", "end": "b", "hours": 10.0}
    verdict = _verdict(dark, {"avg_clouds": 10}, {"illumination": 95, "up_during_dark": True})
    assert verdict["level"] == "yellow"


def test_active_meteor_showers_december():
    events = _active_meteor_showers(datetime(2026, 12, 22))
    names = {e["name"] for e in events}
    assert "Úrsidas" in names  # 17–26 Dez
    assert "Perseidas" not in names
    # Géminidas (4–17 Dez) já terminou a 22 Dez.
    assert "Géminidas" not in names


def test_active_meteor_showers_july():
    events = _active_meteor_showers(datetime(2026, 7, 20))
    names = {e["name"] for e in events}
    assert "Perseidas" in names  # 17 Jul – 24 Ago
    assert "Géminidas" not in names


def test_crossings_accepts_vectorized_times(app):
    """``find_discrete`` avalia a indicadora com vectores de ``Time``.

    Regressão: ``_altitude_of`` forçava ``float()``, o que rebentava quando
    o Skyfield passava um vector de instantes e a janela escura ficava vazia.
    """
    import numpy as np

    from app.ephemeris.service import ts
    from app.tonight.service import _crossings

    # Ciclo diário com fase conhecida: dois cruzamentos de 0° estritamente
    # interiores num intervalo de 24 horas (ascendente e descendente).
    def daily_alt(t):
        # Função que aceita escalar e vector (ufunc do numpy).
        return 45.0 * np.cos((t.tt - 2461397.0) * 2.0 * np.pi)

    with app.app_context():
        t0 = ts.utc(2026, 12, 22, 0, 0)
        t1 = t0 + 1.0
        crossings = _crossings(daily_alt, t0, t1, 0.0)

    assert len(crossings) >= 2
    ups = [up for _, up in crossings]
    assert True in ups and False in ups


def test_build_weather_summary_uses_quality_model():
    """seeing/transparência usam o modelo de ``app.weather.quality``.

    A segunda hora tem vento em altitude de 42,5 km/h (média 120/180 m) e
    80 % de nuvens: deve degradar para Médio/Pobre, ao contrário da primeira
    hora (calma e céu limpo → Bom/Excelente).
    """
    from datetime import timedelta

    from app.tonight.service import _build_weather_summary

    now = datetime.now(UTC)
    t1 = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")
    t2 = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:00")
    weather = {
        "hourly": {
            "time": [t1, t2],
            "cloud_cover": [5, 80],
            "temperature_2m": [15, 15],
            "relative_humidity_2m": [60, 70],
            "wind_speed_10m": [5, 25],
            "wind_speed_120m": [10, 40],
            "wind_speed_180m": [12, 45],
            "visibility": [30_000, 20_000],
            "dew_point_2m": [8, 10],
        }
    }
    summary = _build_weather_summary(weather, UTC)
    assert len(summary["hourly"]) == 2
    first, second = summary["hourly"]
    assert first["seeing"] == "Bom"
    assert first["transparency"] == "Excelente"
    assert second["seeing"] == "Médio"
    assert second["transparency"] == "Pobre"
    # Chaves i18n dos rótulos (traduzíveis na interface).
    assert first["seeing_key"] == "seeing_good"
    assert first["transparency_key"] == "transparency_excellent"
    assert second["seeing_key"] == "seeing_average"
    assert second["transparency_key"] == "transparency_poor"
    assert summary["avg_clouds"] is not None
    assert summary["status"] == "Nuvens intermitentes"
    assert summary["status_key"] == "weather_status_intermittent"


def test_build_weather_summary_tolerates_legacy_cache():
    """Cache antigo sem os campos novos não rebenta; degrada graciosamente."""
    from datetime import timedelta

    from app.tonight.service import _build_weather_summary

    now = datetime.now(UTC)
    t1 = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")
    weather = {
        "hourly": {
            "time": [t1],
            "cloud_cover": [5],
            "temperature_2m": [15],
            "relative_humidity_2m": [60],
            "wind_speed_10m": [7],
        }
    }
    summary = _build_weather_summary(weather, UTC)
    assert len(summary["hourly"]) == 1
    row = summary["hourly"][0]
    assert row["seeing"] == "Bom"
    assert row["transparency"] == "Excelente"
    # Mesmo com cache antigo, as chaves i18n são sempre derivadas dos rótulos.
    assert row["seeing_key"] == "seeing_good"
    assert row["transparency_key"] == "transparency_excellent"


def test_build_weather_summary_without_data():
    """Sem dados meteorológicos o resumo fica em 'Sem dados'."""
    from app.tonight.service import _build_weather_summary

    summary = _build_weather_summary(None, UTC)
    assert summary["status"] == "Sem dados"
    assert summary["status_key"] == "weather_status_no_data"
    assert summary["hourly"] == []


# -- _to_local / _fmt_hm ---------------------------------------------------------


def test_to_local_aceita_datetime_utc():
    """``_to_local`` converte datetime UTC (sem ``utc_datetime``) e ingénuo."""
    from datetime import UTC, datetime, timedelta, timezone

    from app.tonight.service import _to_local

    # Objeto com utc_datetime (Time de Skyfield simulado).
    class FakeTime:
        def utc_datetime(self):
            return datetime(2026, 12, 25, 22, 0, tzinfo=UTC)

    tz = timezone(timedelta(hours=2))
    local = _to_local(FakeTime(), tz)
    assert local.hour == 0  # 22:00 UTC + 2h
    assert local.tzinfo is not None

    # Datetime ingénuo → assume UTC.
    naive = _to_local(datetime(2026, 12, 25, 22, 0), tz)
    assert naive.hour == 0


def test_fmt_hm_sem_instante_devolve_travessao():
    from app.tonight.service import _fmt_hm

    assert _fmt_hm(None, UTC) == "—"


def test_fmt_hm_overflow_devolve_travessao():
    """Um instante impossível não rebenta o formador."""

    from app.tonight.service import _fmt_hm

    class BoomTime:
        def utc_datetime(self):
            raise OverflowError("demasiado longe")

    assert _fmt_hm(BoomTime(), UTC) == "—"


def test_format_hm_local_partilhado():
    """O formador partilhado ``format_hm_local`` cobre os mesmos casos."""
    from datetime import timedelta, timezone

    from app.timezone_utils import format_hm_local

    tz = timezone(timedelta(hours=2))

    # Sem instante → travessão.
    assert format_hm_local(None, tz) == "—"

    # Time de Skyfield simulado (objecto com utc_datetime).
    class FakeTime:
        def utc_datetime(self):
            from datetime import UTC, datetime

            return datetime(2026, 12, 25, 22, 0, tzinfo=UTC)

    assert format_hm_local(FakeTime(), tz) == "00:00"

    # Datetime ingénuo → assume UTC e converte.
    from datetime import datetime

    assert format_hm_local(datetime(2026, 12, 25, 22, 0), tz) == "00:00"

    # Overflow não rebente o formador.
    class BoomTime:
        def utc_datetime(self):
            raise OverflowError("demasiado longe")

    assert format_hm_local(BoomTime(), tz) == "—"


# -- _crossings -------------------------------------------------------------------


def test_crossings_falha_devolve_lista_vazia(app):
    """Se ``find_discrete`` rebentar, ``crossings`` degrada para vazio."""
    from unittest.mock import patch

    from app.ephemeris.service import ts
    from app.tonight.service import _crossings

    # ``_crossings`` é o alias de ``app.ephemeris.sun.crossings``; o patch
    # aponta para o ``find_discrete`` usado dentro desse módulo.
    with patch("app.ephemeris.sun.find_discrete", side_effect=RuntimeError("falha")):
        with app.app_context():
            t0 = ts.utc(2026, 12, 25, 0, 0)
            assert _crossings(lambda t: 1.0, t0, t0 + 1.0, 0.0) == []


# Os testes da janela escura migraram para tests/test_ephemeris_sun.py, quando
# ``_solar_dark_window`` passou a função partilhada ``app.ephemeris.sun``.


# -- _moon_phase_name (ramos em falta) -------------------------------------------


def test_moon_phase_names_ramos_intermedios():
    from app.tonight.service import _moon_phase_name

    assert _moon_phase_name(3.0) == "Crescente Côncava"  # < 5.54
    assert _moon_phase_name(10.0) == "Gibosa Crescente"  # < 12.92
    assert _moon_phase_name(18.0) == "Gibosa Minguante"  # < 20.30
    assert _moon_phase_name(25.0) == "Minguante Côncava"  # < 27.68


def test_moon_phase_key_matches_name():
    """A chave i18n da fase lunar acompanha o nome (mesma tabela)."""
    from app.tonight.service import _moon_phase_key, _moon_phase_name

    pares = {
        0.5: ("Lua Nova", "moon_phase_new"),
        7.4: ("Quarto Crescente", "moon_phase_first_quarter"),
        14.8: ("Lua Cheia", "moon_phase_full"),
        22.0: ("Quarto Minguante", "moon_phase_last_quarter"),
        29.0: ("Lua Nova", "moon_phase_new"),  # fim do ciclo recomeça
    }
    for idade, (nome, chave) in pares.items():
        assert _moon_phase_name(idade) == nome
        assert _moon_phase_key(idade) == chave


# -- _moon_info --------------------------------------------------------------------


def test_moon_info_falha_devolve_valores_por_defeito(app):
    """Se o cálculo da Lua rebentar, o dict devolve os valores neutros."""
    from unittest.mock import patch

    import app.tonight.service as tonight

    with patch.object(tonight, "planets", None):  # KeyError em planets["moon"]
        with app.app_context():
            from datetime import timedelta

            from app.ephemeris.service import ts

            t0 = ts.utc(2026, 12, 25, 0, 0)
            info = tonight._moon_info(object(), t0, t0 + timedelta(days=1), UTC)
    assert info["phase_name"] == "—"
    assert info["illumination"] is None
    assert info["rise"] is None and info["set"] is None
    assert info["up_during_dark"] is False


# -- _fetch_weather ----------------------------------------------------------------


def test_fetch_weather_falha_devolve_none():
    """Sem rede/JSON válido, ``_fetch_weather`` degrada para None."""
    from unittest.mock import patch

    import app.tonight.service as tonight

    with patch("app.utils.safe_get", side_effect=OSError("sem rede")):
        assert tonight._fetch_weather(38.7, -9.1) is None


# -- _build_weather_summary (ramos em falta) ---------------------------------------


def test_build_weather_summary_ignora_horas_invalidas_e_passadas():
    from datetime import timedelta

    from app.tonight.service import _build_weather_summary

    now = datetime.now(UTC)
    passado = (now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:00")
    futuro = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%S:%z")  # formato estranho
    valido = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:00")
    weather = {
        "hourly": {
            "time": [passado, futuro, valido],
            "cloud_cover": [10, None, 5],
            "temperature_2m": [10, 10, 12],
            "relative_humidity_2m": [50, 50, 50],
            "wind_speed_10m": [5, 5, 5],
        }
    }
    summary = _build_weather_summary(weather, UTC)
    # A hora passada é ignorada; a inválida salta o except ValueError;
    # a válida entra (nuvens 5 < len → incluída).
    assert len(summary["hourly"]) == 1
    assert summary["avg_clouds"] == 5
    assert summary["status"] == "Céu propício"


def test_build_weather_summary_salta_hora_sem_nuvens():
    from datetime import timedelta

    from app.tonight.service import _build_weather_summary

    now = datetime.now(UTC)
    t1 = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")
    weather = {"hourly": {"time": [t1], "cloud_cover": [None], "wind_speed_10m": [3]}}
    summary = _build_weather_summary(weather, UTC)
    assert summary["hourly"] == []
    assert summary["avg_clouds"] is None


def test_build_weather_summary_cceu_encoberto():
    from datetime import timedelta

    from app.tonight.service import _build_weather_summary

    now = datetime.now(UTC)
    t1 = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")
    weather = {
        "hourly": {
            "time": [t1],
            "cloud_cover": [90],
            "temperature_2m": [8],
            "relative_humidity_2m": [95],
            "wind_speed_10m": [30],
        }
    }
    summary = _build_weather_summary(weather, UTC)
    assert summary["status"] == "Céu encoberto"


def test_build_weather_summary_hora_com_fuso_converte_para_utc():
    from datetime import timedelta

    from app.tonight.service import _build_weather_summary

    now = datetime.now(UTC)
    t1 = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00+00:00")
    weather = {
        "hourly": {
            "time": [t1],
            "cloud_cover": [20],
            "temperature_2m": [10],
            "relative_humidity_2m": [60],
            "wind_speed_10m": [5],
        }
    }
    summary = _build_weather_summary(weather, UTC)
    assert len(summary["hourly"]) == 1


# -- _sample_target_curve ----------------------------------------------------------


def test_sample_target_curve_janela_inexistente():
    from app.tonight.service import _sample_target_curve

    alt, time, points = _sample_target_curve(object(), object(), None, None)
    assert alt == -90.0 and time is None and points == []


def test_sample_target_curve_altitude_com_falha(app):
    """Amostragem tolerante: falhas de altitude contam como −90°."""
    from datetime import timedelta

    from app.tonight.service import _sample_target_curve

    with app.app_context():
        from app.ephemeris.service import ts

        t0 = ts.utc(2026, 12, 25, 0, 0)
        # 90 minutos → passos exatos de 15 min (0, 15, ..., 90) = 7 pontos.
        alt, best, points = _sample_target_curve(object(), object(), t0, t0 + timedelta(minutes=90))
    assert alt == -90.0
    assert best is None
    assert len(points) == 7
    assert all(p[1] == -90.0 for p in points)


# -- _build_targets ---------------------------------------------------------------


def test_build_targets_planetas_indisponiveis_e_db_em_falha(app):
    """Sem kernel DE440 nem BD, a lista degrada para o catálogo Messier."""
    from unittest.mock import patch

    import app.tonight.service as tonight
    from app.ephemeris.service import ts

    with patch.object(tonight, "planets", None):  # KeyError → except
        with patch.object(tonight, "ts", ts):
            with patch(
                "app.models.CelestialObject.query",
                new=_BrokenQuery(),
            ):
                with patch.object(tonight, "_sample_target_curve", return_value=(50.0, None, [])):
                    with app.app_context():
                        targets = tonight._build_targets(_FakeObserver(), None, None, UTC)
    # Sem kernel DE440 nem BD, o fallback Messier entra e os alvos são calculados.
    assert len(targets) > 0
    assert all(t["class"] for t in targets)


class _BrokenQuery:
    """Query que rebenta, forçando o fallback do catálogo Messier."""

    def all(self):
        raise RuntimeError("BD indisponível")


class _FakeAltAz(tuple):
    """Tuplo ``(alt, az, dist)`` como o Skyfield devolve em ``altaz()``."""

    def __new__(cls, alt_deg, az_deg=0.0, dist_km=400.0):
        from types import SimpleNamespace

        alt = SimpleNamespace(degrees=alt_deg)
        az = SimpleNamespace(degrees=az_deg)
        dist = SimpleNamespace(km=dist_km)
        return super().__new__(cls, (alt, az, dist))


class _FakeObserve:
    def __init__(self, alt_deg, az_deg=0.0, dist_km=400.0):
        self._alt = alt_deg
        self._az = az_deg
        self._dist = dist_km

    def apparent(self):
        return self

    def altaz(self):
        return _FakeAltAz(self._alt, self._az, self._dist)


class _FakeAt:
    def __init__(self, alt_deg, raise_on_observe=False):
        self._alt = alt_deg
        self._raise = raise_on_observe

    def observe(self, body):
        if self._raise:
            raise RuntimeError("falha de efemérides")
        return _FakeObserve(self._alt)


class _FakeObserver:
    def __init__(self, alt_deg=45.0, raise_on_observe=False):
        self._alt = alt_deg
        self._raise = raise_on_observe

    def at(self, t):
        return _FakeAt(self._alt, self._raise)


def test_build_targets_alvo_com_falha_e_saltado(app):
    """Um corpo cujas efemérides rebentam não derruba a lista."""
    from unittest.mock import patch

    import app.tonight.service as tonight
    from app.ephemeris.service import ts

    with patch.object(tonight, "planets", {"sun": object(), "moon": object()}):
        with patch.object(tonight, "ts", ts):
            with patch("app.models.CelestialObject.query") as q:
                q.all.return_value = []
                with patch.object(tonight, "messier_entries", return_value=[]):
                    with app.app_context():
                        targets = tonight._build_targets(
                            _FakeObserver(raise_on_observe=True), None, None, UTC
                        )
    assert targets == []


# -- _curve_minutes / caminho em lote ------------------------------------------------


def test_curve_minutes_sem_janela_devolve_lista_vazia():
    from app.tonight.service import _curve_minutes

    assert _curve_minutes(None, None) == []


def test_curve_minutes_passo_de_15_minutos(app):
    """A grelha (0, 15, ..., 90) tem 7 pontos, igual à amostragem escalar."""
    from datetime import timedelta

    from app.ephemeris.service import ts
    from app.tonight.service import _curve_minutes

    with app.app_context():
        t0 = ts.utc(2026, 12, 25, 0, 0)
        minutes = _curve_minutes(t0, t0 + timedelta(minutes=90))
    assert minutes == [0.0, 15.0, 30.0, 45.0, 60.0, 75.0, 90.0]


def test_build_targets_usa_caminho_escalar_quando_serie_empilhada_falha(app):
    """Se a série empilhada não vier, o caminho escalar (com _sample_target_curve) corre."""
    from datetime import timedelta
    from unittest.mock import patch

    import app.tonight.service as tonight
    from app.ephemeris.service import ts

    called = {"scalar": 0}

    def fake_scalar(body, observer, ws, we):
        called["scalar"] += 1
        return 50.0, None, [[0, 50.0]]

    with app.app_context():
        t0 = ts.utc(2026, 12, 25, 0, 0)
        t1 = t0 + timedelta(minutes=90)
        with patch.object(tonight, "planets", {}):
            with patch.object(tonight, "ts", ts):
                with patch("app.models.CelestialObject.query") as q:
                    q.all.side_effect = RuntimeError("sem BD")
                    with patch.object(
                        tonight,
                        "messier_entries",
                        return_value=[
                            {
                                "name": "M31",
                                "ra": 0.712,
                                "dec": 41.269,
                                "magnitude": 3.4,
                                "size_arcmin": 178.0,
                            }
                        ],
                    ):
                        with patch(
                            "app.ephemeris.catalog_plan.catalog_altitude_series",
                            return_value=None,
                        ):
                            with patch.object(
                                tonight, "_sample_target_curve", side_effect=fake_scalar
                            ):
                                targets = tonight._build_targets(_FakeObserver(), t0, t1, UTC)
    assert called["scalar"] == 1
    assert len(targets) == 1
    assert targets[0]["name"] == "M31"


# -- _photographed_messier_names ----------------------------------------------------


def test_photographed_messier_names_cruza_galeria(app):
    from app import db
    from app.models import GalleryImage
    from app.tonight.service import _photographed_messier_names

    with app.app_context():
        db.session.add(GalleryImage(filename="a.fits", filepath="/x", target_name="Messier 31"))
        db.session.add(GalleryImage(filename="b.fits", filepath="/y", title="M42 e mais"))
        db.session.add(GalleryImage(filename="c.fits", filepath="/z", target_name=None, title=None))
        db.session.add(GalleryImage(filename="d.fits", filepath="/w", target_name="NGC 224"))
        db.session.commit()
        names = _photographed_messier_names()
    assert names == {"M31", "M42"}


def test_photographed_messier_names_falha_da_query(app):
    """BD indisponível → conjunto vazio, sem exceção."""
    from unittest.mock import patch

    from app.tonight.service import _photographed_messier_names

    with app.app_context():
        with patch("app.models.GalleryImage.query") as q:
            q.with_entities.return_value.all.side_effect = RuntimeError("BD")
            assert _photographed_messier_names() == set()


# -- _build_iss_passes -------------------------------------------------------------


def test_build_iss_passes_sem_janela_devolve_vazio():
    from app.tonight.service import _build_iss_passes

    assert _build_iss_passes(_FakeObserver(), None, None, UTC) == []


def test_build_iss_passes_tle_indisponivel(app):
    """``get_iss`` a falhar ou devolver None → lista vazia."""
    from unittest.mock import patch

    import app.tonight.service as tonight
    from app.ephemeris.service import ts

    with app.app_context():
        t0 = ts.utc(2026, 12, 25, 0, 0)
        with patch.object(tonight, "get_iss", side_effect=OSError("sem TLE")):
            assert tonight._build_iss_passes(_FakeObserver(), t0, t0 + 0.1, UTC) == []
        with patch.object(tonight, "get_iss", return_value=None):
            assert tonight._build_iss_passes(_FakeObserver(), t0, t0 + 0.1, UTC) == []


def test_build_iss_passes_falha_nos_cruzamentos(app):
    from unittest.mock import MagicMock, patch

    import app.tonight.service as tonight
    from app.ephemeris.service import ts

    with patch.object(tonight, "get_iss", return_value=object()):
        with patch.object(tonight, "earth", MagicMock()):
            with patch.object(tonight, "_crossings", side_effect=RuntimeError("falha")):
                with app.app_context():
                    t0 = ts.utc(2026, 12, 25, 0, 0)
                    assert tonight._build_iss_passes(_FakeObserver(), t0, t0 + 0.1, UTC) == []


def test_build_iss_passes_agrupa_pares_e_ignora_desalinhados(app):
    """Pares ascendente→descendente formam passes; pares fora de fase são pulados."""
    from unittest.mock import MagicMock, patch

    import app.tonight.service as tonight
    from app.ephemeris.service import ts

    with app.app_context():
        t0 = ts.utc(2026, 12, 25, 0, 0)
        t1 = t0 + 0.02
        t2 = t0 + 0.05
        t3 = t0 + 0.08
        # (desc, asc) → pulado; (asc, desc) → passe completo.
        crossings = [(t1, False), (t2, True), (t3, False)]
        with patch.object(tonight, "get_iss", return_value=object()):
            with patch.object(tonight, "earth", MagicMock()):
                with patch.object(tonight, "_crossings", return_value=crossings):
                    passes = tonight._build_iss_passes(_FakeObserver(45.0), t0, t0 + 0.1, UTC)
    assert len(passes) == 1
    p = passes[0]
    assert p["max_alt"] == 45.0
    # O observador simulado devolve azimute 0° → "N → N".
    assert p["direction"] == "N → N"
    assert p["duration_min"] >= 0


def test_build_iss_passes_amostragem_com_falha_usa_valores_neutros(app):
    """Se a amostragem do pico rebentar, o passe fica com 0.0 e '—'."""
    from unittest.mock import MagicMock, patch

    import app.tonight.service as tonight
    from app.ephemeris.service import ts

    with app.app_context():
        t0 = ts.utc(2026, 12, 25, 0, 0)
        crossings = [(t0 + 0.02, True), (t0 + 0.05, False)]
        with patch.object(tonight, "get_iss", return_value=object()):
            with patch.object(tonight, "earth", MagicMock()):
                with patch.object(tonight, "_crossings", return_value=crossings):
                    passes = tonight._build_iss_passes(
                        _FakeObserver(raise_on_observe=True), t0, t0 + 0.1, UTC
                    )
    assert len(passes) == 1
    assert passes[0]["max_alt"] == 0.0
    assert passes[0]["direction"] == "—"
    assert passes[0]["max_magnitude"] is None


# -- _verdict (ramos em falta) -------------------------------------------------------


def test_verdict_sem_dados_meteorologicos_e_amarelo():
    from app.tonight.service import _verdict

    dark = {"start": "a", "end": "b", "hours": 8.0}
    verdict = _verdict(dark, {"avg_clouds": None}, {"illumination": None, "up_during_dark": False})
    assert verdict["level"] == "yellow"


def test_verdict_nuvens_intermitentes_e_amarelo():
    from app.tonight.service import _verdict

    dark = {"start": "a", "end": "b", "hours": 8.0}
    verdict = _verdict(dark, {"avg_clouds": 40}, {"illumination": None, "up_during_dark": False})
    assert verdict["level"] == "yellow"


def test_verdict_lua_cheia_abaixo_do_horizonte():
    from app.tonight.service import _verdict

    dark = {"start": "a", "end": "b", "hours": 8.0}
    verdict = _verdict(dark, {"avg_clouds": 10}, {"illumination": 95, "up_during_dark": False})
    assert verdict["level"] == "green"
    # Razões são dicts i18n ({text, key, vars}); o texto visível está em "text".
    assert any("abaixo do horizonte" in r["text"] for r in verdict["reasons"])
    assert all(r["key"].startswith("tonight_reason_") for r in verdict["reasons"])
    assert verdict["label_key"] == "tonight_verdict_green"


# -- build_tonight ------------------------------------------------------------------


def _patch_tonight_deps(monkeypatch, dark=None, targets=None, photographed=None):
    """Substitui as dependências pesadas de ``build_tonight`` por dublês."""
    from unittest.mock import patch

    import app.tonight.service as tonight

    stack = []
    stack.append(patch.object(tonight, "_observer", lambda *a, **k: _FakeObserver()))
    stack.append(
        patch.object(
            tonight,
            "solar_dark_window",
            return_value=dark or {"start": None, "end": None, "hours": 0.0},
        )
    )
    stack.append(
        patch.object(tonight, "_sun_events", return_value={"sunrise": None, "sunset": None})
    )
    stack.append(patch.object(tonight, "_fetch_weather", return_value=None))
    stack.append(
        patch.object(
            tonight,
            "_moon_info",
            return_value={
                "phase_name": "—",
                "illumination": None,
                "age_days": None,
                "rise": None,
                "set": None,
                "up_during_dark": False,
            },
        )
    )
    stack.append(patch.object(tonight, "_build_targets", return_value=targets or []))
    stack.append(
        patch.object(tonight, "_photographed_messier_names", return_value=photographed or set())
    )
    stack.append(patch.object(tonight, "_build_iss_passes", return_value=[]))
    stack.append(patch.object(tonight, "_active_meteor_showers", return_value=[]))
    for p in stack:
        p.start()
    return stack


def test_build_tonight_cache_hit_devolve_sem_recalcular(monkeypatch):
    """Um resultado em cache válido é devolvido directamente."""
    from unittest.mock import patch

    import app.tonight.service as tonight

    cached = {"version": 1, "generated_at": "x"}
    with patch.object(tonight.ExternalCacheService, "get", return_value=cached):
        with patch.object(tonight, "_observer", side_effect=AssertionError("não deve correr")):
            result = tonight.build_tonight(38.7, -9.1, "Lisboa")
    assert result is cached


def test_build_tonight_cache_corrompido_recalcula(monkeypatch):
    """Cache com versão errada é ignorada e o painel é reconstruído."""
    from unittest.mock import patch

    import app.tonight.service as tonight

    with patch.object(tonight.ExternalCacheService, "get", return_value={"version": 0}):
        stack = _patch_tonight_deps(monkeypatch)
        with patch.object(tonight.ExternalCacheService, "set") as mock_set:
            result = tonight.build_tonight(38.7, -9.1, "Lisboa")
        for p in stack:
            p.stop()
    assert result["version"] == 1
    mock_set.assert_called_once()


def test_build_tonight_falha_no_cache_nao_e_fatal(monkeypatch):
    """``ExternalCacheService.get`` a rebentar → reconstrução normal."""
    from unittest.mock import patch

    import app.tonight.service as tonight

    with patch.object(tonight.ExternalCacheService, "get", side_effect=RuntimeError("BD")):
        stack = _patch_tonight_deps(monkeypatch)
        with patch.object(tonight.ExternalCacheService, "set"):
            result = tonight.build_tonight(38.7, -9.1, "Lisboa")
        for p in stack:
            p.stop()
    assert result["version"] == 1


def test_build_tonight_countdown_e_fotografados(app, monkeypatch):
    """Janela futura gera countdown; alvo fotografado fica marcado."""
    from datetime import timedelta
    from unittest.mock import MagicMock, patch

    import app.tonight.service as tonight
    from app.ephemeris.service import ts

    with app.app_context():
        t_fixed = ts.utc(2026, 12, 25, 12, 0)
        fake_ts = MagicMock()
        fake_ts.utc.return_value = t_fixed
        t_dark = t_fixed + timedelta(hours=2)
        dark = {"start": t_dark, "end": t_dark + timedelta(hours=6), "hours": 6.0}
        stack = _patch_tonight_deps(
            monkeypatch,
            dark=dark,
            targets=[{"name": "M31", "photographed": False}],
            photographed={"M31"},
        )
        with patch.object(tonight, "ts", fake_ts):
            with patch.object(tonight.ExternalCacheService, "set"):
                result = tonight.build_tonight(38.7, -9.1, "Lisboa")
        for p in stack:
            p.stop()
    assert result["dark"]["countdown_minutes"] == 120
    assert result["targets"][0]["photographed"] is True
    assert result["messier_progress"]["photographed"] == 1


def test_build_tonight_ephemeris_indisponivel_relativa(app, monkeypatch):
    """``EphemerisDataUnavailable`` propaga-se (o caller decide o retry).

    A classe é importada de ``app.tonight.service`` (a referência ligada no
    import) — é a mesma classe que ``_observer`` lança. Historicamente outros
    testes recarregavam ``app.ephemeris.service`` com ``importlib.reload``,
    criando um objeto de classe distinto; esse reload foi eliminado (ver
    ``tests/test_no_module_reload.py``), mas importar da referência local
    mantém o teste à prova dessa classe de bugs.
    """
    from unittest.mock import patch

    import app.tonight.service as tonight
    from app.tonight.service import EphemerisDataUnavailable

    with patch.object(tonight, "_observer", side_effect=EphemerisDataUnavailable("sem kernel")):
        with pytest.raises(EphemerisDataUnavailable):
            tonight.build_tonight(38.7, -9.1, "Lisboa")


def test_build_tonight_falha_inesperada_relativa(app, monkeypatch):
    """Outras exceções também propagam (log + raise)."""
    from unittest.mock import patch

    import app.tonight.service as tonight

    with patch.object(tonight, "_observer", side_effect=RuntimeError("falha")):
        with pytest.raises(RuntimeError):
            tonight.build_tonight(38.7, -9.1, "Lisboa")


def test_build_tonight_falha_ao_guardar_cache_nao_e_fatal(monkeypatch):
    """O resultado é devolvido mesmo se o ``set`` do cache falhar."""
    from unittest.mock import patch

    import app.tonight.service as tonight

    stack = _patch_tonight_deps(monkeypatch)
    with patch.object(tonight.ExternalCacheService, "set", side_effect=RuntimeError("BD")):
        result = tonight.build_tonight(38.7, -9.1, "Lisboa")
    for p in stack:
        p.stop()
    assert result["version"] == 1


# -- ramos remanescentes -----------------------------------------------------------


# ``test_solar_dark_window_descida_e_nascer_posteriores`` migrado para
# tests/test_ephemeris_sun.py (janela escura passou a módulo partilhado).


def test_build_weather_summary_hora_com_texto_invalido():
    """Uma hora irconvertível é saltada sem rebentar o resumo."""
    from datetime import timedelta

    from app.tonight.service import _build_weather_summary

    now = datetime.now(UTC)
    valido = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")
    weather = {
        "hourly": {
            "time": ["não-é-uma-hora", valido],
            "cloud_cover": [10, 20],
            "temperature_2m": [5, 6],
            "relative_humidity_2m": [50, 50],
            "wind_speed_10m": [3, 3],
        }
    }
    summary = _build_weather_summary(weather, UTC)
    assert len(summary["hourly"]) == 1


def test_build_targets_com_objetos_da_bd(app):
    """Objetos do catálogo da BD entram na lista com magnitude/tamanho."""
    from unittest.mock import patch

    import app.tonight.service as tonight
    from app import db
    from app.ephemeris.service import ts
    from app.models import CelestialObject

    with app.app_context():
        obj = CelestialObject(name="NGC 7000", ra=320.0, dec=30.0, magnitude=4.0, size_arcmin=120)
        db.session.add(obj)
        db.session.commit()
        with patch.object(tonight, "planets", None):  # sem kernel → só a BD
            with patch.object(tonight, "ts", ts):
                with patch.object(tonight, "_sample_target_curve") as curve:
                    curve.return_value = (40.0, None, [])
                    targets = tonight._build_targets(_FakeObserver(), None, None, UTC)
    assert len(targets) == 1
    t = targets[0]
    assert t["name"] == "NGC 7000"
    assert t["magnitude"] == 4.0
    assert t["size_arcmin"] == 120
    assert t["is_planet"] is False
    assert t["photographable"] is False  # 120' > campo do Seestar (90')


def test_build_targets_alvo_nunca_observavel_e_excluido(app):
    """Alvo abaixo da altitude mínima em toda a janela não entra na lista.

    Determinístico: o observador falso devolve -20° (nunca visível) e a
    janela ``None`` faz ``_sample_target_curve`` devolver -90°, por isso
    ambas as condições do filtro (``max_alt`` e ``alt_now`` abaixo de
    ``MIN_TARGET_ALTITUDE``) são verdadeiras e o alvo é saltado.
    """
    from unittest.mock import patch

    import app.tonight.service as tonight
    from app.ephemeris.service import ts

    with patch.object(tonight, "PLANET_TARGETS", [("Saturno", "saturn")]):
        with patch.object(tonight, "planets", {"saturn": object()}):
            with patch.object(tonight, "ts", ts):
                with patch("app.models.CelestialObject.query") as q:
                    q.all.return_value = []
                    with patch.object(tonight, "messier_entries", return_value=[]):
                        with app.app_context():
                            targets = tonight._build_targets(_FakeObserver(-20.0), None, None, UTC)
    assert targets == []


def test_build_targets_corpo_com_falha_e_saltado(app):
    """Um corpo cujas efemérides rebentam não derruba a construção da lista."""
    from unittest.mock import patch

    import app.tonight.service as tonight
    from app.ephemeris.service import ts

    with patch.object(tonight, "PLANET_TARGETS", [("Sol", "sun")]):
        with patch.object(tonight, "planets", {"sun": object()}):
            with patch.object(tonight, "ts", ts):
                with patch("app.models.CelestialObject.query") as q:
                    q.all.return_value = []
                    with patch.object(tonight, "messier_entries", return_value=[]):
                        with app.app_context():
                            targets = tonight._build_targets(
                                _FakeObserver(raise_on_observe=True), None, None, UTC
                            )
    assert targets == []


# -- calendário lunar no painel "Esta Noite" -------------------------------------


def test_build_tonight_inclui_calendario_lunar(monkeypatch):
    """O payload inclui as 4 próximas fases principais com data/hora local."""
    import re
    from unittest.mock import patch

    import app.tonight.service as tonight

    stack = _patch_tonight_deps(monkeypatch)
    with patch.object(tonight.ExternalCacheService, "set"):
        result = tonight.build_tonight(38.7, -9.1, "Lisboa")
    for p in stack:
        p.stop()

    phases = result["moon"]["next_phases"]
    assert len(phases) == 4
    assert {p["phase_key"] for p in phases} == {
        "moon_phase_new",
        "moon_phase_first_quarter",
        "moon_phase_full",
        "moon_phase_last_quarter",
    }
    for p in phases:
        assert p["phase_name"]  # fallback PT visível
        # Data/hora local no formato DD/MM HH:MM (ano incluído se diferente).
        assert re.fullmatch(r"\d{2}/\d{2}(/\d{4})? \d{2}:\d{2}", p["when"])


def test_build_tonight_calendario_lunar_em_falha_nao_e_fatal(monkeypatch):
    """Falha no calendário lunar não rebenta o painel: campo fica ``None``."""
    from unittest.mock import patch

    import app.tonight.service as tonight

    with patch.object(tonight, "next_moon_phases", side_effect=RuntimeError("boom")):
        stack = _patch_tonight_deps(monkeypatch)
        with patch.object(tonight.ExternalCacheService, "set"):
            result = tonight.build_tonight(38.7, -9.1, "Lisboa")
        for p in stack:
            p.stop()
    assert result["moon"]["next_phases"] is None
