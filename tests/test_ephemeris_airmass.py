# SPDX-License-Identifier: GPL-2.0-only
"""Testes da masa de aire (fórmula de Kasten & Young, 1989)."""

import pytest

from app.ephemeris.airmass import airmass


def test_vertical_vale_um():
    """Na vertical (altitude 90°) a atmosfera atravessada vale ~1.

    A fórmula de Kasten-Young não atinge exactamente 1,000 na vertical
    (dá 0,9997); o desvio é negligenciável face ao valor de referência.
    """
    assert airmass(90.0) == pytest.approx(1.0, abs=5e-4)


@pytest.mark.parametrize(
    ("altitude", "esperado"),
    [
        (45.0, 1.41),  # sin 45° ≈ 0.7071 → X ≈ 1.413
        (30.0, 1.99),  # X ≈ 1.994
        (10.0, 5.59),  # X ≈ 5.59
        (0.0, 37.92),  # no horizonte X ≈ 38 (o sec(z) divergiria)
    ],
)
def test_valores_conhecidos(altitude, esperado):
    """Valores de referência da fórmula de Kasten & Young."""
    assert airmass(altitude) == pytest.approx(esperado, abs=0.01)


def test_abaixo_do_horizonte_devolve_none():
    """Altitude abaixo do limite de validade não tem significado físico."""
    assert airmass(-1.0) is None
    assert airmass(-45.0) is None


def test_limite_inferior_ainda_e_valido():
    """O limite de validade é -0,4°: logo acima devolve valor finito."""
    resultado = airmass(-0.3)
    assert resultado is not None
    assert resultado > 37.92  # ainda pior que no horizonte


def test_masa_de_aire_decresce_com_a_altitude():
    """Quanto mais alto o alvo, menos atmosfera: função monotonicamente decrescente."""
    altitudes = [5.0, 10.0, 20.0, 40.0, 60.0, 80.0, 90.0]
    valores = [airmass(a) for a in altitudes]
    assert all(v is not None for v in valores)
    # Filtra os None para o tipo ficar fechado em float (o assert acima já o
    # garante; o filtro satisfaz o verificador estático).
    numericos = [v for v in valores if v is not None]
    assert numericos == sorted(numericos, reverse=True)
