# SPDX-License-Identifier: GPL-2.0-only
"""Testes do parser nativo de elementos orbitais MPC (R2-6, sem pandas).

As linhas de fixture são reais, extraídas de ``CometEls.txt`` e
``MPCORB.DAT.gz`` do Minor Planet Center (amostra de 24/12/2026).
"""

from __future__ import annotations

import gzip

import pytest
from skyfield.api import load
from skyfield.timelib import julian_day

from app.ephemeris.mpc_parser import (
    CometElements,
    _designation_matches,
    _parse_float,
    comet_to_orbit,
    decode_epoch_packed,
    find_comet,
    find_minor_planet,
    iter_comets,
    iter_mpcorb,
    minor_planet_to_orbit,
    parse_comet_line,
    parse_mpcorb_line,
)

# --- Fixtures: linhas reais do CometEls.txt --------------------------------
HALLEY_LINE = (
    "0001P         2061 07 29.7602  0.570744  0.968042  112.0966   59.1953  162.2003  "
    "20261224   5.5  3.2  1P/Halley                                                "
    "MPC191592"
)

ENCKE_LINE = (
    "0002P         2027 02 10.2272  0.338583  0.847331  187.2887  334.0197   11.3479  "
    "20261224  14.7  4.0  2P/Encke                                                 MPC "
    "xxxxx"
)

PANSTARRS_LINE = (
    "0512P         2026 12  3.7882  4.802600  0.156462  308.6002   73.7260   12.5708  "
    "20261224  13.8  4.0  512P/PANSTARRS                                           MPEC "
    "2026-W28"
)

UNNUMBERED_LINE = (
    "    CJ42E00A  2028 09 13.9885  1.277122  0.934837  335.5762  172.3196   37.8720  "
    "20261224  13.5  4.0  C/1942 EA (Vaisala)                                      MPEC "
    "2026-K60"
)

# --- Fixtures: linhas reais do MPCORB.DAT ----------------------------------
CERES_LINE = (
    "00001    3.34  0.15 K2669 274.41935   73.29420   80.24863   10.58803  0.0796923  "
    "0.21430445   2.7655526  0 E2026-SD4  7376 127 1801-2026 0.82 M-v 30k MPCORBFIT  4000 "
    "     (1) Ceres              20260922"
)

PALLAS_LINE = (
    "00002    4.12  0.15 K2669 254.24963  310.96993  172.88661   34.93279  0.2307001  "
    "0.21383960   2.7695590  0 E2026-U44  9075 124 1804-2026 0.77 M-c 28k MPCORBFIT  4000 "
    "     (2) Pallas             20261017"
)

VESTA_LINE = (
    "00004    3.25  0.15 K2669  81.19019  151.46856  103.70135    7.14393  0.0902037  "
    "0.27161836   2.3613660  0 E2026-U73  7672 113 1821-2026 0.84 M-p 18k MPCORBFIT  4000 "
    "     (4) Vesta              20261023"
)

HYGIEA_LINE = (
    "00010    5.65  0.15 K2669 252.03443  312.42429  283.11984    3.82953  0.1067093  "
    "0.17621255   3.1509741  0 E2026-WD2  4303 102 1849-2026 0.79 M-v 3Ek MPCORBFIT  0000 "
    "    (10) Hygiea             20261124"
)

COMET_HEADER_LINES = [
    "Comet Orbital Elements from Minor Planet Center (header line)",
    "",
    "     XXX not a data line",
]
MPCORB_HEADER_LINES = ["MPCORB.DAT header (linha curta)", ""]


@pytest.fixture
def comet_file(tmp_path):
    """Ficheiro CometEls.txt de teste com cabeçalho e linhas de dados reais."""
    path = tmp_path / "comets_bright.txt"
    path.write_text(
        "\n".join(COMET_HEADER_LINES + [HALLEY_LINE, ENCKE_LINE, PANSTARRS_LINE, UNNUMBERED_LINE])
        + "\n",
        encoding="ascii",
    )
    return path


@pytest.fixture
def mpcorb_file(tmp_path):
    """Ficheiro MPCORB.DAT.gz de teste com cabeçalho e linhas de dados reais."""
    path = tmp_path / "MPCORB.DAT.gz"
    content = "\n".join(MPCORB_HEADER_LINES + [CERES_LINE, PALLAS_LINE, VESTA_LINE, HYGIEA_LINE])
    with gzip.open(path, "wt", encoding="ascii") as fobj:
        fobj.write(content + "\n")
    return path


# ---------------------------------------------------------------------------
# Descodificação do epoch empacotado
# ---------------------------------------------------------------------------
def test_decode_epoch_packed():
    # Convenção MPC: year = 100*n(s[0]) + int(s[1:3]); K = 20 → 2026.
    assert decode_epoch_packed("K2669") == (2026, 6, 9)
    # J = 19 → 1925 (epochs históricos de catalogação antiga).
    assert decode_epoch_packed("J2531") == (1925, 3, 1)
    # Minúsculas são normalizadas.
    assert decode_epoch_packed("k2669") == (2026, 6, 9)


# ---------------------------------------------------------------------------
# Parsing de linhas do CometEls
# ---------------------------------------------------------------------------
def test_parse_comet_line_halley():
    comet = parse_comet_line(HALLEY_LINE)
    assert comet is not None
    assert comet.number == "0001"
    assert comet.orbit_type == "P"
    assert (comet.perihelion_year, comet.perihelion_month) == (2061, 7)
    assert comet.perihelion_day == pytest.approx(29.7602)
    assert comet.perihelion_distance_au == pytest.approx(0.570744)
    assert comet.eccentricity == pytest.approx(0.968042)
    assert comet.argument_of_perihelion_degrees == pytest.approx(112.0966)
    assert comet.longitude_of_ascending_node_degrees == pytest.approx(59.1953)
    assert comet.inclination_degrees == pytest.approx(162.2003)
    assert comet.designation == "1P/Halley"


def test_parse_comet_line_unnumbered():
    # Cometas não numerados: 4 espaços iniciais + tipo orbital + designação empacotada.
    comet = parse_comet_line(UNNUMBERED_LINE)
    assert comet is not None
    assert comet.number == ""
    assert comet.orbit_type == "C"
    # Coluna empacotada (5-12) tem 7 caracteres; o tipo orbital fica à parte
    # (mesma convenção de colunas do skyfield.data.mpc).
    assert comet.designation_packed == "J42E00A"
    assert comet.designation == "C/1942 EA (Vaisala)"
    assert comet.perihelion_distance_au == pytest.approx(1.277122)
    assert comet.eccentricity == pytest.approx(0.934837)


@pytest.mark.parametrize("line", COMET_HEADER_LINES)
def test_parse_comet_line_rejects_non_data(line):
    assert parse_comet_line(line) is None


def test_parse_comet_line_truncated_is_none():
    # Linha com campos numéricos em falta → inválida.
    assert parse_comet_line("0001P         2061 07 29.7602") is None


# ---------------------------------------------------------------------------
# Parsing de linhas do MPCORB
# ---------------------------------------------------------------------------
def test_parse_mpcorb_line_ceres():
    planet = parse_mpcorb_line(CERES_LINE)
    assert planet is not None
    assert planet.designation_packed == "00001"
    assert planet.epoch_packed == "K2669"
    assert planet.mean_anomaly_degrees == pytest.approx(274.41935)
    assert planet.argument_of_perihelion_degrees == pytest.approx(73.29420)
    assert planet.longitude_of_ascending_node_degrees == pytest.approx(80.24863)
    assert planet.inclination_degrees == pytest.approx(10.58803)
    assert planet.eccentricity == pytest.approx(0.0796923)
    assert planet.semimajor_axis_au == pytest.approx(2.7655526)
    assert planet.designation == "(1) Ceres"


@pytest.mark.parametrize("line", MPCORB_HEADER_LINES)
def test_parse_mpcorb_line_rejects_non_data(line):
    assert parse_mpcorb_line(line) is None


def test_parse_mpcorb_line_short_is_none():
    # Linhas de dados do MPCORB têm 202 colunas; linhas mais curtas são cabeçalho.
    assert parse_mpcorb_line(CERES_LINE[:100]) is None


def test_parse_float_rejeita_valor_nao_numerico():
    """Campo numérico não vazio mas inválido devolve None (não rebenta)."""
    assert _parse_float("banana") is None
    assert _parse_float("1.2.3") is None
    # Campos válidos e vazios mantêm o comportamento esperado.
    assert _parse_float("  2.5  ") == 2.5
    assert _parse_float("   ") is None


def test_parse_mpcorb_line_epoch_em_falta_ou_mal_formado():
    """Epoch empacotado vazio (coluna 21-25) ou fora do formato rejeita a linha."""
    # Epoch em falta → None (ramo "not epoch_packed").
    epoch_vazio = CERES_LINE[:20] + "     " + CERES_LINE[25:]
    assert parse_mpcorb_line(epoch_vazio) is None
    # Epoch com formato inválido: 1 carácter + "26XY" não é todo dígitos.
    epoch_mau = CERES_LINE[:20] + "K26XY" + CERES_LINE[25:]
    assert parse_mpcorb_line(epoch_mau) is None


def test_parse_mpcorb_line_elemento_orbital_em_falta():
    """Qualquer elemento orbital em falta invalida a linha inteira."""
    # Anomalia média (colunas 27-35) em falta → None.
    sem_anomalia = CERES_LINE[:26] + "         " + CERES_LINE[35:]
    assert parse_mpcorb_line(sem_anomalia) is None
    # Semieixo maior (colunas 93-103) em falta → None.
    sem_a = CERES_LINE[:92] + "           " + CERES_LINE[103:]
    assert parse_mpcorb_line(sem_a) is None


# ---------------------------------------------------------------------------
# Correspondência de designações
# ---------------------------------------------------------------------------
def test_designation_matches_token_boundary():
    # "2P" não pode corresponder a "512P/PANSTARRS" (fronteira de token).
    assert _designation_matches("2P/Encke", "2P") is True
    assert _designation_matches("512P/PANSTARRS", "2P") is False
    assert _designation_matches("512P/PANSTARRS", "512P") is True
    # Alvo numérico só corresponde a objetos numerados.
    assert _designation_matches("(1) Ceres", "1") is True
    assert _designation_matches("(12) Example", "1") is False
    # Correspondência numérica sem zeros à esquerda.
    assert _designation_matches("x", "2", extra_keys=("0002",)) is True
    assert _designation_matches("x", "0002", extra_keys=("2",)) is True


def _comet_designation(path, target: str) -> str:
    """Helper de teste: exige correspondência e devolve a designação."""
    comet = find_comet(path, target)
    assert comet is not None, f"sem correspondência para {target!r}"
    return comet.designation


def _minor_planet_designation(path, target: str) -> str:
    """Helper de teste: exige correspondência e devolve a designação."""
    planet = find_minor_planet(path, target)
    assert planet is not None, f"sem correspondência para {target!r}"
    return planet.designation


def test_find_comet_matching(comet_file):
    assert _comet_designation(comet_file, "halley") == "1P/Halley"
    assert _comet_designation(comet_file, "1P/HALLEY") == "1P/Halley"
    assert _comet_designation(comet_file, "encke") == "2P/Encke"
    # Substring com fronteira de token: "2P" → 2P/Encke, nunca 512P/PANSTARRS.
    assert _comet_designation(comet_file, "2P") == "2P/Encke"
    assert _comet_designation(comet_file, "512P") == "512P/PANSTARRS"
    # Designação empacotada e número.
    assert _comet_designation(comet_file, "0001P") == "1P/Halley"
    assert _comet_designation(comet_file, "0001") == "1P/Halley"
    assert _comet_designation(comet_file, "1") == "1P/Halley"
    assert _comet_designation(comet_file, "2") == "2P/Encke"
    # Nome dentro da designação legível (cometa não numerado).
    assert _comet_designation(comet_file, "vaisala") == "C/1942 EA (Vaisala)"
    # Sem correspondência.
    assert find_comet(comet_file, "zzz") is None
    assert find_comet(comet_file, "") is None


def test_find_minor_planet_matching(mpcorb_file):
    assert _minor_planet_designation(mpcorb_file, "ceres") == "(1) Ceres"
    assert _minor_planet_designation(mpcorb_file, "(1) Ceres") == "(1) Ceres"
    # Alvo numérico → só o objeto com esse número (não "12", não "10").
    assert _minor_planet_designation(mpcorb_file, "1") == "(1) Ceres"
    assert _minor_planet_designation(mpcorb_file, "2") == "(2) Pallas"
    assert _minor_planet_designation(mpcorb_file, "10") == "(10) Hygiea"
    # Designação empacotada.
    assert _minor_planet_designation(mpcorb_file, "00001") == "(1) Ceres"
    assert _minor_planet_designation(mpcorb_file, "00010") == "(10) Hygiea"
    assert _minor_planet_designation(mpcorb_file, "vesta") == "(4) Vesta"


def test_find_minor_planet_alvo_vazio(mpcorb_file):
    """Alvo vazio (ou só espaços) devolve None sem percorrer o ficheiro."""
    assert find_minor_planet(mpcorb_file, "") is None
    assert find_minor_planet(mpcorb_file, "   ") is None
    assert find_minor_planet(mpcorb_file, "zzz") is None


# ---------------------------------------------------------------------------
# Iteração em streaming (texto simples e gzip)
# ---------------------------------------------------------------------------
def test_iter_comets_skips_headers(comet_file):
    comets = list(iter_comets(comet_file))
    assert len(comets) == 4
    assert {c.designation for c in comets} == {
        "1P/Halley",
        "2P/Encke",
        "512P/PANSTARRS",
        "C/1942 EA (Vaisala)",
    }


def test_iter_mpcorb_reads_gz(mpcorb_file):
    planets = list(iter_mpcorb(mpcorb_file))
    assert len(planets) == 4
    assert {p.designation for p in planets} == {
        "(1) Ceres",
        "(2) Pallas",
        "(4) Vesta",
        "(10) Hygiea",
    }


# ---------------------------------------------------------------------------
# Construção de órbitas keplerianas (sem DE440 — apenas GM solar e Timescale)
# ---------------------------------------------------------------------------
def test_comet_to_orbit_halley_perihelion_distance():
    ts = load.timescale()
    comet = parse_comet_line(HALLEY_LINE)
    assert comet is not None
    orbit = comet_to_orbit(comet, ts)

    # Órbita heliocêntrica (NAIF 10 = Sol).
    assert orbit.center == 10

    # No periélio a distância heliocêntrica deve ser igual a q.
    t_peri = ts.tt(comet.perihelion_year, comet.perihelion_month, comet.perihelion_day)
    assert orbit.at(t_peri).distance().au == pytest.approx(comet.perihelion_distance_au, abs=1e-6)


def test_comet_to_orbit_parabolic():
    # Excentricidade exactamente 1.0 → semilatus rectum p = 2q (ramo parabólico).
    parabolic = CometElements(
        number="",
        orbit_type="C",
        designation_packed="",
        perihelion_year=2026,
        perihelion_month=1,
        perihelion_day=1.0,
        perihelion_distance_au=1.0,
        eccentricity=1.0,
        argument_of_perihelion_degrees=0.0,
        longitude_of_ascending_node_degrees=0.0,
        inclination_degrees=0.0,
        designation="TEST/PARABOLIC",
        reference="",
    )
    ts = load.timescale()
    orbit = comet_to_orbit(parabolic, ts)
    t_peri = ts.tt(2026, 1, 1)
    assert orbit.at(t_peri).distance().au == pytest.approx(1.0, abs=1e-9)


def test_minor_planet_to_orbit_ceres():
    ts = load.timescale()
    planet = parse_mpcorb_line(CERES_LINE)
    assert planet is not None
    orbit = minor_planet_to_orbit(planet, ts)

    assert orbit.center == 10

    # Epoch empacotado K2669 → 2026-06-09 (meio-dia TT).
    t_epoch = ts.tt_jd(julian_day(2026, 6, 9) - 0.5)
    r_epoch = orbit.at(t_epoch).distance().au

    # A distância no epoch deve estar entre o periélio e o apoélio.
    a, e = planet.semimajor_axis_au, planet.eccentricity
    assert a * (1 - e) <= r_epoch <= a * (1 + e)
    # Valor esperado por Kepler (M = 274.42° → r ≈ 2.766 AU).
    assert r_epoch == pytest.approx(2.766, abs=0.01)
