# SPDX-License-Identifier: GPL-2.0-only
"""Testes da melhor janela sem Lua (``app.ephemeris.window``).

A intersecção dos intervalos de escuridão astronómica com os instantes em
que a Lua está abaixo do horizonte é simulada com os mesmos padrões de
``tests/test_ephemeris_sun.py`` (cruzamentos e altitudes simulados,
instantes reais de Skyfield para as comparações e aritmética de tempos).
"""

from datetime import UTC, datetime
from unittest.mock import patch

import app.ephemeris.window as window_mod
from app.ephemeris.service import ts

_START = datetime(2026, 12, 25, 20, 0, tzinfo=UTC)


# --- dark_intervals ---------------------------------------------------------


def test_dark_intervals_sem_escuridao_devolve_lista_vazia(app):
    """Sol sempre acima do limiar: nenhum intervalo escuro."""
    t0 = ts.utc(2026, 12, 25, 20, 0)
    t1 = ts.utc(2026, 12, 26, 20, 0)
    with patch.object(window_mod, "planets", {"sun": object()}):
        with patch.object(window_mod, "altitude_of", return_value=5.0):
            with patch.object(window_mod, "crossings", return_value=[]):
                with app.app_context():
                    ivs = window_mod.dark_intervals(object(), t0, t1)
    assert ivs == []


def test_dark_intervals_ja_escuro_ate_o_nascer(app):
    """Escuridão em curso no início: intervalo de t_start até ao nascer."""
    t0 = ts.utc(2026, 12, 25, 20, 0)
    t_up = ts.utc(2026, 12, 26, 6, 18)
    t1 = ts.utc(2026, 12, 26, 20, 0)
    with patch.object(window_mod, "planets", {"sun": object()}):
        with patch.object(window_mod, "altitude_of", return_value=-25.0):
            with patch.object(window_mod, "crossings", return_value=[(t_up, True)]):
                with app.app_context():
                    ivs = window_mod.dark_intervals(object(), t0, t1)
    assert ivs == [(t0, t_up)]


def test_dark_intervals_descida_e_nascer(app):
    """Não escuro no início: intervalo entre a descida e o nascer."""
    t0 = ts.utc(2026, 12, 25, 20, 0)
    t_down = ts.utc(2026, 12, 25, 21, 30)
    t_up = ts.utc(2026, 12, 26, 6, 18)
    t1 = ts.utc(2026, 12, 26, 20, 0)
    with patch.object(window_mod, "planets", {"sun": object()}):
        with patch.object(window_mod, "altitude_of", return_value=5.0):
            with patch.object(
                window_mod, "crossings", return_value=[(t_down, False), (t_up, True)]
            ):
                with app.app_context():
                    ivs = window_mod.dark_intervals(object(), t0, t1)
    assert ivs == [(t_down, t_up)]


def test_dark_intervals_duas_noites(app):
    """Escuridão em curso + segunda noite dentro do período: dois intervalos."""
    t0 = ts.utc(2026, 12, 25, 23, 37)
    t_up1 = ts.utc(2026, 12, 26, 6, 18)
    t_down2 = ts.utc(2026, 12, 26, 20, 5)
    t1 = ts.utc(2026, 12, 26, 23, 37)
    with patch.object(window_mod, "planets", {"sun": object()}):
        with patch.object(window_mod, "altitude_of", return_value=-25.0):
            # Só a descida da segunda noite é detetada (o nascer seguinte
            # fica para além do período).
            with patch.object(
                window_mod, "crossings", return_value=[(t_up1, True), (t_down2, False)]
            ):
                with app.app_context():
                    ivs = window_mod.dark_intervals(object(), t0, t1)
    assert ivs == [(t0, t_up1), (t_down2, t1)]


def test_dark_intervals_falha_altitude_nao_fatal(app):
    """Falha no instante inicial não rebenta: sem cruzamentos, lista vazia."""
    t0 = ts.utc(2026, 12, 25, 20, 0)
    t1 = ts.utc(2026, 12, 26, 20, 0)

    def flaky(body, observer, t):
        raise RuntimeError("falha de efemérides")

    with patch.object(window_mod, "planets", {"sun": object()}):
        with patch.object(window_mod, "altitude_of", side_effect=flaky):
            with patch.object(window_mod, "crossings", return_value=[]):
                with app.app_context():
                    ivs = window_mod.dark_intervals(object(), t0, t1)
    assert ivs == []


# --- moonless_intervals ------------------------------------------------------


def test_moonless_intervals_lua_abaixo_o_periodo_todo(app):
    """Sem cruzamentos e Lua abaixo no início: todo o período é sem Lua."""
    t0 = ts.utc(2026, 12, 25, 20, 0)
    t1 = ts.utc(2026, 12, 26, 6, 0)
    iv = window_mod.moonless_intervals(t0, t1, [], moon_up_at_start=False)
    assert iv == [(t0, t1)]


def test_moonless_intervals_lua_acima_no_inicio_com_por(app):
    """Lua acima no início e pôr dentro do período: sem Lua só após o pôr."""
    t0 = ts.utc(2026, 12, 25, 20, 0)
    t_set = ts.utc(2026, 12, 25, 23, 30)
    t1 = ts.utc(2026, 12, 26, 6, 0)
    iv = window_mod.moonless_intervals(t0, t1, [(t_set, False)], moon_up_at_start=True)
    assert iv == [(t_set, t1)]


def test_moonless_intervals_lua_nascer_por_interior(app):
    """Lua nasce e põe dentro do período: dois intervalos sem Lua."""
    t0 = ts.utc(2026, 12, 25, 20, 0)
    t_rise = ts.utc(2026, 12, 25, 22, 0)
    t_set = ts.utc(2026, 12, 26, 1, 0)
    t1 = ts.utc(2026, 12, 26, 6, 0)
    iv = window_mod.moonless_intervals(t0, t1, [(t_rise, True), (t_set, False)], False)
    assert iv == [(t0, t_rise), (t_set, t1)]


# --- best_moonless_window ----------------------------------------------------


def test_best_moonless_window_sem_escuridao_devolve_zeros(app):
    """Sem intervalos escuros no período não há janela sem Lua."""
    with patch.object(window_mod, "dark_intervals", return_value=[]):
        with app.app_context():
            result = window_mod.best_moonless_window(object(), _START)
    assert result == {"start": None, "end": None, "hours": 0.0}


def test_best_moonless_window_lua_abaixo_todo_o_periodo(app):
    """Escuridão com a Lua abaixo do horizonte: a janela escura é a janela."""
    t_start = ts.utc(2026, 12, 25, 20, 0)
    t_end = ts.utc(2026, 12, 26, 6, 0)
    darks = [(t_start, t_end)]
    with patch.object(window_mod, "dark_intervals", return_value=darks):
        with patch.object(window_mod, "planets", {"moon": object()}):
            with patch.object(window_mod, "altitude_of", return_value=-15.0):
                with patch.object(window_mod, "crossings", return_value=[]):
                    with app.app_context():
                        result = window_mod.best_moonless_window(object(), _START)
    assert result is not None
    assert result["start"] == t_start
    assert result["end"] == t_end
    assert result["hours"] == 10.0


def test_best_moonless_window_escolhe_trecho_mais_longo(app):
    """Lua contamina o meio da noite: fica o trecho sem Lua mais longo."""
    t_start = ts.utc(2026, 12, 25, 20, 0)
    t_end = ts.utc(2026, 12, 26, 6, 0)
    t_rise = ts.utc(2026, 12, 25, 23, 0)
    t_set = ts.utc(2026, 12, 26, 1, 0)
    darks = [(t_start, t_end)]
    crs = [(t_rise, True), (t_set, False)]
    with patch.object(window_mod, "dark_intervals", return_value=darks):
        with patch.object(window_mod, "planets", {"moon": object()}):
            with patch.object(window_mod, "altitude_of", return_value=-15.0):
                with patch.object(window_mod, "crossings", return_value=crs):
                    with app.app_context():
                        result = window_mod.best_moonless_window(object(), _START)
    # Trechos sem Lua: 20:00–23:00 (3 h) e 01:00–06:00 (5 h) → o mais longo.
    assert result is not None
    assert result["start"] == t_set
    assert result["end"] == t_end
    assert result["hours"] == 5.0


def test_best_moonless_window_lua_acima_todo_o_periodo_devolve_zeros(app):
    """Lua acima do horizonte durante toda a escuridão: sem janela válida."""
    t_start = ts.utc(2026, 12, 25, 20, 0)
    darks = [(t_start, ts.utc(2026, 12, 26, 6, 0))]
    with patch.object(window_mod, "dark_intervals", return_value=darks):
        with patch.object(window_mod, "planets", {"moon": object()}):
            # Lua acima no início e sem descida no período (domina tudo).
            with patch.object(window_mod, "altitude_of", return_value=20.0):
                with patch.object(window_mod, "crossings", return_value=[]):
                    with app.app_context():
                        result = window_mod.best_moonless_window(object(), _START)
    assert result == {"start": None, "end": None, "hours": 0.0}


def test_best_moonless_window_janela_da_noite_seguinte(app):
    """Caso típico de madrugada: escuridão em curso com Lua, e a janela
    sem Lua da noite seguinte (segundo intervalo escuro do período)."""
    t_start = ts.utc(2026, 12, 25, 23, 37)  # madrugada, Lua acima
    t_end = ts.utc(2026, 12, 26, 23, 37)
    t_up1 = ts.utc(2026, 12, 26, 6, 18)  # fim da escuridão em curso
    t_down2 = ts.utc(2026, 12, 26, 20, 5)  # início da escuridão da noite seguinte
    darks = [(t_start, t_up1), (t_down2, t_end)]
    # Lua pôe-se de manhã e nasce ao anoitecer da noite seguinte.
    t_moon_set = ts.utc(2026, 12, 26, 9, 30)
    t_moon_rise = ts.utc(2026, 12, 26, 22, 35)
    crs = [(t_moon_set, False), (t_moon_rise, True)]
    with patch.object(window_mod, "dark_intervals", return_value=darks):
        with patch.object(window_mod, "planets", {"moon": object()}):
            with patch.object(window_mod, "altitude_of", return_value=20.0):
                with patch.object(window_mod, "crossings", return_value=crs):
                    with app.app_context():
                        start_dt = datetime(2026, 12, 25, 23, 37, tzinfo=UTC)
                        result = window_mod.best_moonless_window(object(), start_dt)
    # Sem Lua: 09:30–22:35; intersecção com a 2.ª escuridão: 20:05–22:35.
    assert result is not None
    assert result["start"] == t_down2
    assert result["end"] == t_moon_rise
    assert result["hours"] == round(2.5, 2)


def test_best_moonless_window_falha_devolve_none(app):
    """Falha de efemérides devolve ``None`` (o chamador omite o cartão)."""
    darks = [(ts.utc(2026, 12, 25, 20, 0), ts.utc(2026, 12, 26, 6, 0))]
    with patch.object(window_mod, "dark_intervals", return_value=darks):
        with patch.object(window_mod, "planets", {"moon": object()}):
            with patch.object(window_mod, "altitude_of", side_effect=RuntimeError("falha")):
                with app.app_context():
                    result = window_mod.best_moonless_window(object(), _START)
    assert result is None


def test_best_moonless_window_datetime_naive_assumido_utc(app):
    """Datetime naive é tratado como UTC sem rebentar."""
    naive = datetime(2026, 12, 25, 20, 0)  # sem tzinfo
    with patch.object(window_mod, "dark_intervals", return_value=[]):
        with app.app_context():
            result = window_mod.best_moonless_window(object(), naive)
    assert result == {"start": None, "end": None, "hours": 0.0}


# --- above/below_intervals ----------------------------------------------------


def test_above_intervals_corpo_acima_o_periodo_todo(app):
    """Sem cruzamentos e acima no início: todo o período está acima."""
    t0 = ts.utc(2026, 12, 25, 20, 0)
    t1 = ts.utc(2026, 12, 26, 6, 0)
    iv = window_mod.above_intervals(t0, t1, [], up_at_start=True)
    assert iv == [(t0, t1)]


def test_above_intervals_nascer_por_interior(app):
    """Objeto abaixo no início, cruza para cima e para baixo no interior."""
    t0 = ts.utc(2026, 12, 25, 20, 0)
    t_rise = ts.utc(2026, 12, 25, 22, 0)
    t_set = ts.utc(2026, 12, 26, 1, 0)
    t1 = ts.utc(2026, 12, 26, 6, 0)
    iv = window_mod.above_intervals(t0, t1, [(t_rise, True), (t_set, False)], up_at_start=False)
    assert iv == [(t_rise, t_set)]


def test_below_intervals_complemento_de_above(app):
    """``below_intervals`` é o complemento exacto de ``above_intervals``."""
    t0 = ts.utc(2026, 12, 25, 20, 0)
    t_rise = ts.utc(2026, 12, 25, 22, 0)
    t_set = ts.utc(2026, 12, 26, 1, 0)
    t1 = ts.utc(2026, 12, 26, 6, 0)
    crs = [(t_rise, True), (t_set, False)]
    above = window_mod.above_intervals(t0, t1, crs, up_at_start=False)
    below = window_mod.below_intervals(t0, t1, crs, up_at_start=False)
    assert above == [(t_rise, t_set)]
    assert below == [(t0, t_rise), (t_set, t1)]


# --- best_object_window -------------------------------------------------------


def _two_bodies():
    """Corpos distinguíveis: estrela simulada e Lua no dict ``planets``."""
    star = object()
    moon = object()
    return star, moon


def test_best_object_window_sem_escuridao_devolve_zeros(app):
    """Sem intervalos escuros não há janela para o objeto."""
    with patch.object(window_mod, "dark_intervals", return_value=[]):
        with app.app_context():
            result = window_mod.best_object_window(object(), object(), _START)
    assert result == {"start": None, "end": None, "hours": 0.0}


def test_best_object_window_interseccao_tripla(app):
    """Objeto alto só durante a escuridão sem Lua: janela tripla correcta.

    Cenário: objeto acima de 30° das 21:00 às 04:00; escuridão das 20:00 às
    06:00; sem Lua das 23:00 às 05:00 → intersecção 23:00–04:00 (5 h).
    """
    star, moon = _two_bodies()
    darks = [(ts.utc(2026, 12, 25, 20, 0), ts.utc(2026, 12, 26, 6, 0))]
    moonless = [(ts.utc(2026, 12, 25, 23, 0), ts.utc(2026, 12, 26, 5, 0))]
    # Cruzamentos do objeto (limiar 30°): abaixo no início, sobe às 21:00,
    # desce às 04:00. ``altitude_of`` só é chamado para o instantâneo
    # inicial (``up_at_start``); os cruzamentos vêm do mock.
    crs = [(ts.utc(2026, 12, 25, 21, 0), True), (ts.utc(2026, 12, 26, 4, 0), False)]

    def alt_of(body, observer, t):
        return -10.0  # abaixo do limiar no instantâneo inicial

    with patch.object(window_mod, "planets", {"moon": moon}):
        with patch.object(window_mod, "altitude_of", side_effect=alt_of):
            with patch.object(window_mod, "crossings", return_value=crs):
                with app.app_context():
                    start_dt = datetime(2026, 12, 25, 20, 0, tzinfo=UTC)
                    result = window_mod.best_object_window(
                        object(), star, start_dt, darks=darks, moonless=moonless
                    )
    # Alto 21:00–04:00 ∩ escuro 20:00–06:00 ∩ sem Lua 23:00–05:00 → 23:00–04:00.
    assert result is not None
    assert result["start"] == ts.utc(2026, 12, 25, 23, 0)
    assert result["end"] == ts.utc(2026, 12, 26, 4, 0)
    assert result["hours"] == 5.0


def test_best_object_window_trecho_curto_com_mais_lua_ganha(app):
    """A intersecção tripla não pode ficar pelo trecho escuro mais longo.

    Trecho alto∩escuro A: 20:00–22:00 (2 h) mas sem Lua só 21:50–22:00
    (~0,17 h). Trecho B: 23:00–23:30 (0,5 h) totalmente sem Lua. A janela
    correcta é B — interseccionar por pares "primeiro o trecho escuro mais
    longo" ficaria pelos ~0,17 h de A e dava resposta errada.
    """
    star, moon = _two_bodies()
    darks = [
        (ts.utc(2026, 12, 25, 20, 0), ts.utc(2026, 12, 25, 22, 0)),
        (ts.utc(2026, 12, 25, 23, 0), ts.utc(2026, 12, 25, 23, 30)),
    ]
    moonless = [
        (ts.utc(2026, 12, 25, 21, 50), ts.utc(2026, 12, 25, 22, 0)),
        (ts.utc(2026, 12, 25, 23, 0), ts.utc(2026, 12, 25, 23, 30)),
    ]

    def alt_of(body, observer, t):
        return 45.0  # acima do limiar todo o período (sem cruzamentos)

    with patch.object(window_mod, "planets", {"moon": moon}):
        with patch.object(window_mod, "altitude_of", side_effect=alt_of):
            with patch.object(window_mod, "crossings", return_value=[]):
                with app.app_context():
                    start_dt = datetime(2026, 12, 25, 20, 0, tzinfo=UTC)
                    result = window_mod.best_object_window(
                        object(), star, start_dt, darks=darks, moonless=moonless
                    )
    assert result is not None
    assert result["start"] == ts.utc(2026, 12, 25, 23, 0)
    assert result["end"] == ts.utc(2026, 12, 25, 23, 30)
    assert result["hours"] == 0.5


def test_best_object_window_falha_devolve_none(app):
    """Falha de efemérides devolve ``None`` (o chamador omite a linha)."""
    with patch.object(window_mod, "dark_intervals", return_value=[]):
        with patch.object(window_mod, "altitude_of", side_effect=RuntimeError("falha")):
            with app.app_context():
                result = window_mod.best_object_window(object(), object(), _START)
    # Sem escuridão a função devolve zeros antes de tocar nas altitudes.
    assert result == {"start": None, "end": None, "hours": 0.0}


def test_best_object_window_falha_nas_altitudes_devolve_none(app):
    """Com escuridão mas falha na altitude do objeto, devolve ``None``."""
    darks = [(ts.utc(2026, 12, 25, 20, 0), ts.utc(2026, 12, 26, 6, 0))]
    with patch.object(window_mod, "dark_intervals", return_value=darks):
        with patch.object(window_mod, "altitude_of", side_effect=RuntimeError("falha")):
            with app.app_context():
                result = window_mod.best_object_window(object(), object(), _START)
    assert result is None
