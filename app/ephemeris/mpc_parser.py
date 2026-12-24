"""Parser nativo de elementos orbitais do Minor Planet Center (MPC).

Substitui a dependência de pandas pelo ``skyfield.data.mpc`` (que a exige para
``load_comets_dataframe``/``load_mpcorb_dataframe``), lendo os ficheiros de
largura fixa do MPC em Python puro:

- ``CometEls.txt`` — elementos de cometas (~165 KB, ~990 linhas).
- ``MPCORB.DAT.gz`` — órbitas de asteroides (~91 MB comprimidos, ~1.6M
  linhas), lidos em streaming apenas quando necessário.

As colunas e os algoritmos de descodificação replicam os de
``skyfield.data.mpc`` (1.55): a descodificação do epoch empacotado (ex.
``K2669`` → 2026-06-09) e a construção de órbitas keplerianas heliocêntricas
via ``_KeplerOrbit._from_periapsis`` (cometas) e ``_from_mean_anomaly``
(asteroides), com rotação para o referencial J2000 da eclíptica.

Formatos documentados em:
- https://www.minorplanetcenter.net/iau/info/CometOrbitFormat.html
- https://minorplanetcenter.net/iau/info/MPOrbitFormat.html
"""

from __future__ import annotations

import gzip
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from skyfield.constants import GM_SUN_Pitjeva_2005_km3_s2 as GM_SUN
from skyfield.data.spice import inertial_frames
from skyfield.keplerlib import _KeplerOrbit
from skyfield.timelib import julian_day

# URL oficiais do MPC (mesmas usadas pelo skyfield.data.mpc).
COMET_URL = "https://www.minorplanetcenter.net/iau/MPCORB/CometEls.txt"
MPCORB_URL = "https://www.minorplanetcenter.net/iau/MPCORB/MPCORB.DAT.gz"

# Colunas de largura fixa do CometEls.txt (nome, (início, fim)).
# Apenas os campos necessários para construir a órbita são extraídos.
_COMET_COLUMNS: tuple[tuple[str, tuple[int, int | None]], ...] = (
    ("number", (0, 4)),
    ("orbit_type", (4, 5)),
    ("designation_packed", (5, 12)),
    ("perihelion_year", (14, 18)),
    ("perihelion_month", (19, 21)),
    ("perihelion_day", (22, 29)),
    ("perihelion_distance_au", (30, 39)),
    ("eccentricity", (41, 49)),
    ("argument_of_perihelion_degrees", (51, 59)),
    ("longitude_of_ascending_node_degrees", (61, 69)),
    ("inclination_degrees", (71, 79)),
    ("designation", (102, 158)),
    ("reference", (159, None)),  # pode exceder a coluna 168 (ex. "98, 1083")
)

# Colunas de largura fixa do MPCORB.DAT (apenas as necessárias para a órbita).
_MPCORB_COLUMNS: tuple[tuple[str, tuple[int, int]], ...] = (
    ("designation_packed", (0, 7)),
    ("epoch_packed", (20, 25)),
    ("mean_anomaly_degrees", (26, 35)),
    ("argument_of_perihelion_degrees", (37, 46)),
    ("longitude_of_ascending_node_degrees", (48, 57)),
    ("inclination_degrees", (59, 68)),
    ("eccentricity", (70, 79)),
    ("semimajor_axis_au", (92, 103)),
    ("designation", (166, 194)),
)

# Linhas de dados do MPCORB têm 202 colunas; o cabeçalho é mais curto.
_MPCORB_DATA_MIN_LENGTH = 200

# Expressão que identifica linhas de dados do CometEls: cometas numerados
# (4 dígitos + tipo orbital) ou não numerados (4 espaços + tipo orbital, com a
# designação empacotada nas colunas 5-12). Tipos: P=periódico, D=deduzido,
# C=não periódico, X=elíptico, A=hiperbólico não confirmado, I interestelar.
_COMET_DATA_RE = re.compile(r"^(?:\d{4}|    )[PDCXAI]")


@dataclass(frozen=True)
class CometElements:
    """Elementos orbitais de um cometa lidos do ``CometEls.txt``."""

    number: str
    orbit_type: str
    designation_packed: str
    perihelion_year: int
    perihelion_month: int
    perihelion_day: float
    perihelion_distance_au: float
    eccentricity: float
    argument_of_perihelion_degrees: float
    longitude_of_ascending_node_degrees: float
    inclination_degrees: float
    designation: str
    reference: str


@dataclass(frozen=True)
class MinorPlanet:
    """Elementos orbitais de um asteroide lidos do ``MPCORB.DAT``."""

    designation_packed: str
    epoch_packed: str
    mean_anomaly_degrees: float
    argument_of_perihelion_degrees: float
    longitude_of_ascending_node_degrees: float
    inclination_degrees: float
    eccentricity: float
    semimajor_axis_au: float
    designation: str


def _slice(line: str, start: int, end: int | None) -> str:
    """Extrai um campo de largura fixa tolerando linhas mais curtas."""
    return line[start:end] if end is not None else line[start:]


def _parse_float(raw: str) -> float | None:
    """Converte um campo numérico do MPC; devolve ``None`` se estiver vazio."""
    raw = raw.strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _decode_packed_number(char: str) -> int:
    """Descodifica um carácter do formato empacotado do MPC.

    Dígitos valem o próprio valor; letras maiúsculas seguem a convenção MPC
    (``A`` = 10, ..., ``Z`` = 35, ``a`` = 36, ..., ``z`` = 61), ou seja
    ``ord(c) - 55`` para maiúsculas e ``ord(c) - 61`` para minúsculas.
    """
    if char.isdigit():
        return ord(char) - 48
    return ord(char.upper()) - 55


def _designation_matches(
    designation: str, target_upper: str, extra_keys: tuple[str, ...] = ()
) -> bool:
    """Verifica se a designação legível corresponde ao alvo pedido.

    Três níveis de correspondência, por ordem de especificidade:

    1. Igualdade exacta (case-insensitive) na designação ou nas chaves
       adicionais (designação empacotada, número).
    2. Igualdade numérica: alvo só dígitos (ex. ``"2"``) corresponde ao
       número sem zeros à esquerda (ex. ``"0002"`` → ``"2P/Encke"``).
    3. Substring com fronteira de token: o alvo deve aparecer como token
       isolado (limitado por não-alfanuméricos ou extremos da string), para
       que ``"2P"`` não corresponda a ``"512P/PANSTARRS"``.
    """
    designation_upper = designation.upper()
    if designation_upper == target_upper:
        return True

    for key in extra_keys:
        key_upper = key.upper()
        if not key_upper:
            continue
        if key_upper == target_upper:
            return True
        # Correspondência numérica sem zeros à esquerda (ex. "2" ↔ "0002").
        if target_upper.isdigit() and key_upper.isdigit():
            target_digits = target_upper.lstrip("0")
            key_digits = key_upper.lstrip("0")
            if target_digits and key_digits == target_digits:
                return True

    if target_upper.isdigit():
        # Alvo puramente numérico: só corresponde a objetos numerados — o
        # número entre parênteses ou a designação empacotada. Substring
        # genérica seria ambígua (ex. "1" corresponderia a "1083 T-1").
        numbered = re.match(r"^\((\d+)\)", designation)
        if numbered is not None:
            return numbered.group(1).lstrip("0") == target_upper.lstrip("0")
        return False

    pattern = re.compile(rf"(?<![0-9A-Za-z]){re.escape(target_upper)}(?![0-9A-Za-z])")
    return bool(pattern.search(designation_upper))


def decode_epoch_packed(epoch: str) -> tuple[int, int, int]:
    """Descodifica um epoch empacotado do MPC (5 caracteres, ex. ``K2669``).

    Convenção: ``year = 100 * n(s[0]) + int(s[1:3])``, ``month = n(s[3])``,
    ``day = n(s[4])``. Exemplo: ``K2669`` → (2026, 6, 9).
    """
    year = 100 * _decode_packed_number(epoch[0]) + int(epoch[1:3])
    month = _decode_packed_number(epoch[3])
    day = _decode_packed_number(epoch[4])
    return year, month, day


def parse_comet_line(line: str) -> CometElements | None:
    """Analisa uma linha de dados do ``CometEls.txt``; ``None`` se inválida."""
    if not _COMET_DATA_RE.match(line):
        return None

    fields = {name: _slice(line, start, end) for name, (start, end) in _COMET_COLUMNS}

    year = _parse_float(fields["perihelion_year"])
    month = _parse_float(fields["perihelion_month"])
    day = _parse_float(fields["perihelion_day"])
    q = _parse_float(fields["perihelion_distance_au"])
    e = _parse_float(fields["eccentricity"])
    argperi = _parse_float(fields["argument_of_perihelion_degrees"])
    node = _parse_float(fields["longitude_of_ascending_node_degrees"])
    inc = _parse_float(fields["inclination_degrees"])

    if (
        year is None
        or month is None
        or day is None
        or q is None
        or e is None
        or argperi is None
        or node is None
        or inc is None
    ):
        return None

    return CometElements(
        number=fields["number"].strip(),
        orbit_type=fields["orbit_type"].strip(),
        designation_packed=fields["designation_packed"].strip(),
        perihelion_year=int(year),
        perihelion_month=int(month),
        perihelion_day=day,
        perihelion_distance_au=q,
        eccentricity=e,
        argument_of_perihelion_degrees=argperi,
        longitude_of_ascending_node_degrees=node,
        inclination_degrees=inc,
        designation=fields["designation"].strip(),
        reference=fields["reference"].strip(),
    )


def parse_mpcorb_line(line: str) -> MinorPlanet | None:
    """Analisa uma linha de dados do ``MPCORB.DAT``; ``None`` se inválida.

    Linhas de cabeçalho, vazias ou de secção são ignoradas (devolvem
    ``None``); apenas linhas de dados com as colunas numéricas obrigatórias
    são convertidas.
    """
    if len(line) < _MPCORB_DATA_MIN_LENGTH:
        return None

    fields = {name: _slice(line, start, end) for name, (start, end) in _MPCORB_COLUMNS}

    epoch_packed = fields["epoch_packed"].strip()
    if not epoch_packed or len(epoch_packed) != 5:
        return None
    # Epoch empacotado válido: 1 carácter + 2 dígitos + 2 dígitos.
    if not epoch_packed[1:].isdigit():
        return None

    mean_anomaly = _parse_float(fields["mean_anomaly_degrees"])
    argperi = _parse_float(fields["argument_of_perihelion_degrees"])
    node = _parse_float(fields["longitude_of_ascending_node_degrees"])
    inc = _parse_float(fields["inclination_degrees"])
    e = _parse_float(fields["eccentricity"])
    a = _parse_float(fields["semimajor_axis_au"])

    if (
        mean_anomaly is None
        or argperi is None
        or node is None
        or inc is None
        or e is None
        or a is None
    ):
        return None

    return MinorPlanet(
        designation_packed=fields["designation_packed"].strip(),
        epoch_packed=epoch_packed,
        mean_anomaly_degrees=mean_anomaly,
        argument_of_perihelion_degrees=argperi,
        longitude_of_ascending_node_degrees=node,
        inclination_degrees=inc,
        eccentricity=e,
        semimajor_axis_au=a,
        designation=fields["designation"].strip(),
    )


def _open_mpc_file(path: str | Path) -> IO[str]:
    """Abre um ficheiro MPC (texto simples ou ``.gz``) para leitura de linhas."""
    path = Path(path)
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="ascii", errors="replace")
    return open(path, encoding="ascii", errors="replace")


def iter_comets(path: str | Path) -> Iterator[CometElements]:
    """Percorre as linhas de dados do ``CometEls.txt`` em streaming."""
    with _open_mpc_file(path) as fobj:
        for line in fobj:
            comet = parse_comet_line(line)
            if comet is not None:
                yield comet


def iter_mpcorb(path: str | Path) -> Iterator[MinorPlanet]:
    """Percorre as linhas de dados do ``MPCORB.DAT`` (ou ``.gz``) em streaming."""
    with _open_mpc_file(path) as fobj:
        for line in fobj:
            planet = parse_mpcorb_line(line)
            if planet is not None:
                yield planet


def find_comet(path: str | Path, target_name: str) -> CometElements | None:
    """Encontra o cometa cuja designação corresponde ao alvo pedido.

    A correspondência é case-insensitive e aceita designações legíveis
    (ex. ``"halley"`` → ``"1P/Halley"``), designações empacotadas (ex.
    ``"0001P"``) e números (ex. ``"2"`` → ``"2P/Encke"``). Se houver várias
    linhas para a mesma designação, a última é devolvida (o ficheiro está
    ordenado por número e a linha mais recente prevalece).
    """
    target_upper = target_name.strip().upper()
    if not target_upper:
        return None

    matched: CometElements | None = None
    for comet in iter_comets(path):
        # Chaves de pesquisa: designação empacotada, número e a forma crua
        # número+tipo (ex. "0001P"), que é como a designação aparece no ficheiro.
        keys = [comet.designation_packed, comet.number]
        if comet.number:
            keys.append(comet.number + comet.orbit_type)
        if _designation_matches(comet.designation, target_upper, extra_keys=tuple(keys)):
            matched = comet
    return matched


def find_minor_planet(path: str | Path, target_name: str) -> MinorPlanet | None:
    """Encontra o asteroide cuja designação corresponde ao alvo pedido.

    Aceita designações legíveis (``"(1) Ceres"``, ``"ceres"``), designações
    empacotadas (``"00001"``) e números (``"1"`` → ``(1) Ceres``). A
    correspondência é case-insensitive com fronteira de token, para que
    ``"1"`` não corresconda a ``(123) ...`` nem ``(2) Pallas``.
    """
    target_upper = target_name.strip().upper()
    if not target_upper:
        return None

    matched: MinorPlanet | None = None
    for planet in iter_mpcorb(path):
        if _designation_matches(
            planet.designation,
            target_upper,
            extra_keys=(planet.designation_packed,),
        ):
            matched = planet
    return matched


def comet_to_orbit(comet: CometElements, ts: Any) -> Any:
    """Constrói uma órbita kepleriana heliocêntrica para um cometa.

    Segue a lógica de ``skyfield.data.mpc.comet_orbit``: para excentricidade
    igual a 1.0 usa-semilatus rectum ``p = 2q``; caso contrário deriva
    ``a = q / (1 - e)`` e ``p = a(1 - e²)``. O corpo final é devolvido em
    geocêntrico pelo chamador (``sun + orbit``).
    """
    e = comet.eccentricity
    if e == 1.0:
        p = comet.perihelion_distance_au * 2.0
    else:
        a = comet.perihelion_distance_au / (1.0 - e)
        p = a * (1.0 - e * e)

    t_perihelion = ts.tt(comet.perihelion_year, comet.perihelion_month, comet.perihelion_day)

    orbit = _KeplerOrbit._from_periapsis(
        p,
        e,
        comet.inclination_degrees,
        comet.longitude_of_ascending_node_degrees,
        comet.argument_of_perihelion_degrees,
        t_perihelion,
        GM_SUN,
        10,  # NAIF id do Sol — órbita heliocêntrica
        comet.designation,
    )
    orbit._rotation = inertial_frames["ECLIPJ2000"].T
    return orbit


def minor_planet_to_orbit(planet: MinorPlanet, ts: Any) -> Any:
    """Constrói uma órbita kepleriana heliocêntrica para um asteroide.

    Segue a lógica de ``skyfield.data.mpc.mpcorb_orbit``: ``p = a(1 - e²)``
    e epoch empacotado convertido em dia juliano (meio-dia do dia civil,
    ``julian_day(...) - 0.5``).
    """
    e = planet.eccentricity
    a = planet.semimajor_axis_au
    p = a * (1.0 - e * e)

    year, month, day = decode_epoch_packed(planet.epoch_packed)
    epoch_jd = julian_day(year, month, day) - 0.5
    t_epoch = ts.tt_jd(epoch_jd)

    orbit = _KeplerOrbit._from_mean_anomaly(
        p,
        e,
        planet.inclination_degrees,
        planet.longitude_of_ascending_node_degrees,
        planet.argument_of_perihelion_degrees,
        planet.mean_anomaly_degrees,
        t_epoch,
        GM_SUN,
        10,  # NAIF id do Sol — órbita heliocêntrica
        planet.designation,
    )
    orbit._rotation = inertial_frames["ECLIPJ2000"].T
    return orbit
