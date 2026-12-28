# SPDX-License-Identifier: GPL-2.0-only
"""Testes das funções puras do catálogo celeste estático (app/catalog.py)."""

from app.catalog import (
    BINOCULAR_LIMIT,
    MESSIER_CATALOG,
    NUDE_EYE_LIMIT,
    classify_target,
    messier_entries,
    messier_lookup,
    normalize_target_name,
    planner_catalog,
    resolve_messier,
)


def test_messier_catalog_tem_110_entradas_normalizadas():
    """O catálogo Messier tem exactamente 110 objetos com todos os campos."""
    entradas = messier_entries()
    assert len(entradas) == len(MESSIER_CATALOG) == 110
    for entrada in entradas:
        assert set(entrada) == {
            "name",
            "ra",
            "dec",
            "magnitude",
            "size_arcmin",
            "category",
            "description",
        }
        assert entrada["name"].startswith("M")


def test_classify_target_limiares():
    """A classificação respeita os limiares de magnitude do módulo."""
    assert classify_target(None) == "desconhecido"
    assert classify_target(NUDE_EYE_LIMIT - 0.1) == "olho_nu"
    assert classify_target(NUDE_EYE_LIMIT) == "binoculos"
    assert classify_target(BINOCULAR_LIMIT - 0.1) == "binoculos"
    assert classify_target(BINOCULAR_LIMIT) == "telescopio"
    assert classify_target(15.0) == "telescopio"


def test_normalize_target_name_remove_prefixos_e_pontuacao():
    """Prefixos 'messier'/'m', espaços e pontuação são removidos."""
    assert normalize_target_name("Messier 31") == "31"
    assert normalize_target_name("M 42") == "42"
    assert normalize_target_name("m13") == "13"
    assert normalize_target_name("M45 Pleiades") == "45pleiades"
    assert normalize_target_name("  NGC-7000  ") == "ngc7000"
    assert normalize_target_name("") == ""


def test_messier_lookup_cruza_nomes_normalizados():
    """O mapa de lookup resolve designações normalizadas para entradas."""
    lookup = messier_lookup()
    assert len(lookup) == 110
    assert lookup["31"]["name"] == "M31"
    assert lookup["42"]["name"] == "M42"
    # Designações com prefixo redundante convergem para a mesma entrada.
    assert normalize_target_name("Messier 31") in lookup
    assert lookup[normalize_target_name("Messier 31")] is lookup["31"]


def test_resolve_messier_formas_canonicas():
    """As formas "M<n>", "m <n>" e "messier <n>" resolvem a mesma entrada."""
    casos = (
        ("M13", "M13"),
        ("m 31", "M31"),
        ("Messier 42", "M42"),
        ("M 110", "M110"),
        # Texto adicional depois do número não impede a correspondência.
        ("M42 Orion Nebula", "M42"),
    )
    for alvo, esperado in casos:
        entrada = resolve_messier(alvo)
        assert entrada is not None, alvo
        assert entrada["name"] == esperado


def test_planner_catalog_tem_110_messier_mais_polaris():
    """O catálogo do planeador cobre os 110 Messier e a estrela Polaris."""
    catalogo = planner_catalog()
    assert len(catalogo) == 111
    nomes = [entrada["name"] for entrada in catalogo]
    assert nomes == [entrada["name"] for entrada in messier_entries()] + ["Polaris"]
    # Coordenadas idênticas às do catálogo Messier (fonte única) e Polaris
    # circumpolar (Dec ≈ +89,3°).
    por_nome = {entrada["name"]: entrada for entrada in catalogo}
    assert por_nome["M31"] == {"name": "M31", "ra": 0.712, "dec": 41.269}
    assert por_nome["M42"] == {"name": "M42", "ra": 5.588, "dec": -5.391}
    assert por_nome["Polaris"]["ra"] == 2.530
    assert por_nome["Polaris"]["dec"] == 89.264
    for entrada in catalogo:
        assert set(entrada) == {"name", "ra", "dec"}


def test_resolve_messier_exige_prefixo_e_limite():
    """Sem o prefixo Messier (ou fora de 1–110) não há correspondência.

    Evita colisões com designações de asteroides ("1 Ceres") e números soltos,
    que devem continuar a fluir para o catálogo MPC.
    """
    assert resolve_messier("13") is None
    assert resolve_messier("1 Ceres") is None
    assert resolve_messier("2024 AB") is None
    assert resolve_messier("M134") is None
    assert resolve_messier("M0") is None
    assert resolve_messier("Merope") is None
    assert resolve_messier("") is None
