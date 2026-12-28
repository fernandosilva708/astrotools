# SPDX-License-Identifier: GPL-2.0-only
"""Catálogos celestes partilhados (fallback estático e Messier completo).

Este módulo vive fora dos blueprints de rotas para evitar dependências
circulares: dashboard, planeador e serviço "Esta Noite" importam daqui.

- ``MESSIER_CATALOG``: os 110 objetos Messier com magnitude e tamanho
  aparente, permitindo classificar alvos por meio de observação
  (olho nu / binóculos / telescópio) e medir o progresso do catálogo.
- ``planner_catalog()``: catálogo do planeador de sessão (os 110 Messier +
  Polaris), fallback estático quando a tabela ``CelestialObject`` está
  vazia.
- ``PLANET_TARGETS``: planetas observáveis para o painel "Esta Noite".
"""

import re

# Categorias de objeto usadas no catálogo Messier.
TYPE_GALAXY = "Galáxia"
TYPE_NEBULA = "Nebulosa"
TYPE_GLOBULAR = "Cúmulo Globular"
TYPE_OPEN_CLUSTER = "Cúmulo Aberto"

# Limiares de magnitude para classificação do meio de observação.
NUDE_EYE_LIMIT = 6.0
BINOCULAR_LIMIT = 10.0

# Os 110 Messier: (nome, AR em horas, Dec em graus, magnitude, tamanho em
# minutos de arco, categoria, descrição). Magnitude e tamanho aproximados,
# suficientes para triagem de alvos; coordenadas J2000.
MESSIER_CATALOG = [
    ("M1", 5.575, 22.014, 8.4, 6.0, TYPE_NEBULA, "Nebulosa do Caranguejo"),
    ("M2", 21.558, -0.823, 6.5, 12.9, TYPE_GLOBULAR, "Enxame globular de Aquário"),
    ("M3", 13.703, 28.377, 6.2, 18.4, TYPE_GLOBULAR, "Enxame globular de Cãça de Cães"),
    ("M4", 16.374, -26.526, 5.9, 26.0, TYPE_GLOBULAR, "Enxame globular em Escorpião"),
    ("M5", 15.308, 2.081, 5.7, 22.9, TYPE_GLOBULAR, "Enxame globular em Serpente"),
    ("M6", 17.673, -32.253, 4.2, 25.0, TYPE_OPEN_CLUSTER, "Enxame da Borboleta"),
    ("M7", 17.898, -34.793, 3.3, 80.0, TYPE_OPEN_CLUSTER, "Enxame de Ptolomeu"),
    ("M8", 18.110, -24.383, 6.0, 90.0, TYPE_NEBULA, "Nebulosa da Lagoa"),
    ("M9", 17.320, -18.516, 7.7, 12.0, TYPE_GLOBULAR, "Enxame globular em Ofiuco"),
    ("M10", 16.960, -4.100, 6.6, 20.0, TYPE_GLOBULAR, "Enxame globular em Ofiuco"),
    ("M11", 18.851, -6.270, 6.3, 15.0, TYPE_OPEN_CLUSTER, "Enxame do Pato Selvagem"),
    ("M12", 16.795, -1.949, 6.7, 16.0, TYPE_GLOBULAR, "Enxame globular em Ofiuco"),
    ("M13", 16.695, 36.460, 5.8, 20.0, TYPE_GLOBULAR, "Grande Enxame de Hércules"),
    ("M14", 17.627, -3.246, 7.6, 11.0, TYPE_GLOBULAR, "Enxame globular em Ofiuco"),
    ("M15", 21.500, 12.167, 6.2, 18.0, TYPE_GLOBULAR, "Enxame globular em Pégaso"),
    ("M16", 18.313, -13.790, 6.4, 35.0, TYPE_NEBULA, "Nebulosa da Águia"),
    ("M17", 18.340, -16.180, 6.0, 46.0, TYPE_NEBULA, "Nebulosa Ómega"),
    ("M18", 18.331, -17.100, 7.5, 9.0, TYPE_OPEN_CLUSTER, "Enxame em Sagitário"),
    ("M19", 17.044, -26.268, 6.8, 17.0, TYPE_GLOBULAR, "Enxame globular em Ofiuco"),
    ("M20", 18.043, -22.970, 6.3, 28.0, TYPE_NEBULA, "Nebulosa Trífida"),
    ("M21", 18.075, -22.510, 6.5, 16.0, TYPE_OPEN_CLUSTER, "Enxame em Sagitário"),
    ("M22", 18.608, -23.905, 5.1, 48.0, TYPE_GLOBULAR, "Enxame globular em Sagitário"),
    ("M23", 17.952, -18.985, 6.9, 27.0, TYPE_OPEN_CLUSTER, "Enxame em Sagitário"),
    ("M24", 18.281, -18.480, 4.6, 95.0, TYPE_OPEN_CLUSTER, "Nuvem Estelar de Sagitário"),
    ("M25", 18.527, -19.228, 4.6, 40.0, TYPE_OPEN_CLUSTER, "Enxame em Sagitário"),
    ("M26", 18.760, -9.400, 8.0, 15.0, TYPE_OPEN_CLUSTER, "Enxame em Scutum"),
    ("M27", 19.993, 22.721, 7.4, 8.0, TYPE_NEBULA, "Nebulosa do Haltere"),
    ("M28", 18.409, -24.870, 6.8, 15.0, TYPE_GLOBULAR, "Enxame globular em Sagitário"),
    ("M29", 20.399, 38.530, 7.1, 7.0, TYPE_OPEN_CLUSTER, "Enxame em Cisne"),
    ("M30", 21.673, -23.180, 7.2, 12.0, TYPE_GLOBULAR, "Enxame globular em Capricórnio"),
    ("M31", 0.712, 41.269, 3.4, 178.0, TYPE_GALAXY, "Galáxia de Andromeda"),
    ("M32", 0.712, 40.870, 8.1, 8.0, TYPE_GALAXY, "Galáxia elíptica de Andromeda"),
    ("M33", 1.564, 30.660, 5.7, 73.0, TYPE_GALAXY, "Galáxia do Triângulo"),
    ("M34", 2.702, 42.767, 5.5, 35.0, TYPE_OPEN_CLUSTER, "Enxame em Perseu"),
    ("M35", 6.149, 24.342, 5.1, 28.0, TYPE_OPEN_CLUSTER, "Enxame em Gémeos"),
    ("M36", 5.608, 34.133, 6.3, 12.0, TYPE_OPEN_CLUSTER, "Enxame em Auriga"),
    ("M37", 5.873, 32.617, 5.6, 24.0, TYPE_OPEN_CLUSTER, "Enxame em Auriga"),
    ("M38", 5.479, 35.847, 6.4, 21.0, TYPE_OPEN_CLUSTER, "Enxame em Auriga"),
    ("M39", 21.532, 48.433, 4.6, 32.0, TYPE_OPEN_CLUSTER, "Enxame em Cisne"),
    ("M40", 12.373, 58.083, 8.4, 1.0, TYPE_OPEN_CLUSTER, "Dupla Winnecke"),
    ("M41", 6.768, -20.757, 4.5, 38.0, TYPE_OPEN_CLUSTER, "Enxame em Grande Canhão"),
    ("M42", 5.588, -5.391, 4.0, 85.0, TYPE_NEBULA, "Nebulosa de Orion"),
    ("M43", 5.594, -5.170, 9.0, 20.0, TYPE_NEBULA, "Nebulosa de Orion (De Mairan)"),
    ("M44", 8.667, 19.667, 3.7, 95.0, TYPE_OPEN_CLUSTER, "Enxame da Colmeia (Praesepe)"),
    ("M45", 3.790, 24.117, 1.6, 110.0, TYPE_OPEN_CLUSTER, "Pleiades"),
    ("M46", 7.696, -14.812, 6.0, 27.0, TYPE_OPEN_CLUSTER, "Enxame em Proa"),
    ("M47", 7.611, -14.467, 4.4, 13.0, TYPE_OPEN_CLUSTER, "Enxame em Proa"),
    ("M48", 8.230, -5.733, 5.5, 60.0, TYPE_OPEN_CLUSTER, "Enxame em Hidra"),
    ("M49", 12.496, 8.001, 8.4, 10.0, TYPE_GALAXY, "Galáxia elíptica em Virgem"),
    ("M50", 7.053, -8.338, 5.9, 16.0, TYPE_OPEN_CLUSTER, "Enxame em Monoceros"),
    ("M51", 13.498, 47.195, 8.4, 11.0, TYPE_GALAXY, "Galáxia do Remoinho"),
    ("M52", 23.403, 61.588, 7.4, 16.0, TYPE_OPEN_CLUSTER, "Enxame em Cassiopeia"),
    ("M53", 13.215, 18.168, 7.6, 13.0, TYPE_GLOBULAR, "Enxame globular em Cãça de Cães"),
    ("M54", 18.925, -30.460, 7.6, 12.0, TYPE_GLOBULAR, "Enxame globular em Sagitário"),
    ("M55", 19.665, -30.965, 6.3, 19.0, TYPE_GLOBULAR, "Enxame globular em Sagitário"),
    ("M56", 19.277, 30.184, 8.3, 8.0, TYPE_GLOBULAR, "Enxame globular em Lyra"),
    ("M57", 18.893, 33.029, 8.8, 1.4, TYPE_NEBULA, "Nebulosa do Anel"),
    ("M58", 12.628, 11.818, 9.7, 7.0, TYPE_GALAXY, "Galáxia em Virgem"),
    ("M59", 12.701, 11.654, 9.6, 5.0, TYPE_GALAXY, "Galáxia elíptica em Virgem"),
    ("M60", 12.728, 11.553, 8.8, 7.0, TYPE_GALAXY, "Galáxia em Virgem"),
    ("M61", 12.365, 4.473, 9.7, 6.0, TYPE_GALAXY, "Galáxia em Virgem"),
    ("M62", 17.037, -32.057, 6.4, 14.0, TYPE_GLOBULAR, "Enxame globular em Ofiuco"),
    ("M63", 13.264, 42.029, 8.6, 11.0, TYPE_GALAXY, "Galáxia do Girassol"),
    ("M64", 12.945, 21.674, 8.5, 10.0, TYPE_GALAXY, "Galáxia do Olho Negro"),
    ("M65", 11.315, 13.092, 9.3, 8.0, TYPE_GALAXY, "Galáxia em Leão"),
    ("M66", 11.340, 12.991, 8.9, 9.0, TYPE_GALAXY, "Galáxia em Leão"),
    ("M67", 8.857, 11.817, 6.1, 32.0, TYPE_OPEN_CLUSTER, "Enxame antigo em Câncer"),
    ("M68", 12.658, -26.754, 7.8, 11.0, TYPE_GLOBULAR, "Enxame globular em Hidra"),
    ("M69", 18.524, -32.348, 7.6, 12.0, TYPE_GLOBULAR, "Enxame globular em Sagitário"),
    ("M70", 18.721, -32.292, 7.9, 8.0, TYPE_GLOBULAR, "Enxame globular em Sagitário"),
    ("M71", 19.900, 18.779, 8.3, 8.0, TYPE_GLOBULAR, "Enxame globular em Sagitta"),
    ("M72", 20.892, -12.537, 9.3, 6.0, TYPE_GLOBULAR, "Enxame globular em Aquário"),
    ("M73", 20.985, -12.630, 9.0, 2.8, TYPE_OPEN_CLUSTER, "Asterismo em Aquário"),
    ("M74", 1.612, 15.783, 9.4, 10.0, TYPE_GALAXY, "Galáxia em Peixes"),
    ("M75", 20.102, -21.923, 8.5, 6.0, TYPE_GLOBULAR, "Enxame globular em Sagitário"),
    ("M76", 1.760, 51.575, 10.1, 2.0, TYPE_NEBULA, "Nebulosa Borboleta / Peixinho"),
    ("M77", 2.712, -0.013, 8.8, 7.0, TYPE_GALAXY, "Galáxia de Cetus A"),
    ("M78", 5.779, 0.053, 8.3, 8.0, TYPE_NEBULA, "Nebulosa difusa em Orion"),
    ("M79", 5.407, -24.525, 7.7, 9.0, TYPE_GLOBULAR, "Enxame globular em Lebre"),
    ("M80", 16.292, -22.700, 7.3, 10.0, TYPE_GLOBULAR, "Enxame globular em Escorpião"),
    ("M81", 9.926, 69.065, 6.9, 27.0, TYPE_GALAXY, "Galáxia de Bode"),
    ("M82", 9.945, 69.680, 8.4, 11.0, TYPE_GALAXY, "Galáxia do Cigarro"),
    ("M83", 13.625, -29.865, 7.6, 13.0, TYPE_GALAXY, "Galáxia Pinwheel Sul"),
    ("M84", 12.418, 12.887, 9.1, 6.0, TYPE_GALAXY, "Galáxia em Virgem"),
    ("M85", 12.424, 18.190, 9.2, 7.0, TYPE_GALAXY, "Galáxia em Coma Berenices"),
    ("M86", 12.436, 12.960, 8.9, 9.0, TYPE_GALAXY, "Galáxia em Virgem"),
    ("M87", 12.514, 12.391, 8.6, 8.0, TYPE_GALAXY, "Galáxia gigante Virgo A"),
    ("M88", 12.534, 14.420, 9.6, 7.0, TYPE_GALAXY, "Galáxia em Coma Berenices"),
    ("M89", 12.592, 12.554, 9.8, 5.0, TYPE_GALAXY, "Galáxia em Virgem"),
    ("M90", 12.731, 13.163, 9.5, 10.0, TYPE_GALAXY, "Galáxia em Virgem"),
    ("M91", 12.591, 14.497, 9.7, 5.0, TYPE_GALAXY, "Galáxia em Coma Berenices"),
    ("M92", 17.290, 43.136, 6.4, 14.0, TYPE_GLOBULAR, "Enxame globular em Hercules"),
    ("M93", 7.741, -23.861, 6.0, 22.0, TYPE_OPEN_CLUSTER, "Enxame em Proa"),
    ("M94", 12.848, 41.120, 8.2, 7.0, TYPE_GALAXY, "Galáxia em Cães de Caça"),
    ("M95", 10.734, 11.703, 9.7, 6.0, TYPE_GALAXY, "Galáxia em Leão"),
    ("M96", 10.780, 11.820, 9.2, 6.0, TYPE_GALAXY, "Galáxia em Leão"),
    ("M97", 11.247, 55.018, 9.9, 3.0, TYPE_NEBULA, "Nebulosa da Coruja"),
    ("M98", 12.231, 14.900, 10.1, 10.0, TYPE_GALAXY, "Galáxia em Coma Berenices"),
    ("M99", 12.313, 14.413, 9.9, 5.0, TYPE_GALAXY, "Galáxia em Coma Berenices"),
    ("M100", 12.381, 15.819, 9.4, 7.0, TYPE_GALAXY, "Galáxia em Coma Berenices"),
    ("M101", 14.053, 54.349, 7.9, 29.0, TYPE_GALAXY, "Galáxia Pinwheel"),
    ("M102", 15.108, 55.762, 9.9, 5.0, TYPE_GALAXY, "Galáxia (identidade disputada)"),
    ("M103", 1.553, 60.658, 7.4, 8.0, TYPE_OPEN_CLUSTER, "Enxame em Cassiopeia"),
    ("M104", 12.667, -11.623, 8.0, 9.0, TYPE_GALAXY, "Galáxia do Sombrero"),
    ("M105", 10.797, 12.582, 9.3, 4.0, TYPE_GALAXY, "Galáxia elíptica em Leão"),
    ("M106", 12.316, 47.304, 8.4, 19.0, TYPE_GALAXY, "Galáxia em Cães de Caça"),
    ("M107", 16.543, -13.054, 8.1, 13.0, TYPE_GLOBULAR, "Enxame globular em Ofiuco"),
    ("M108", 11.192, 55.671, 10.0, 9.0, TYPE_GALAXY, "Galáxia em Ursa Major"),
    ("M109", 11.010, 53.522, 9.8, 7.0, TYPE_GALAXY, "Galáxia em Ursa Major"),
    ("M110", 0.674, 41.685, 8.5, 17.0, TYPE_GALAXY, "Galáxia elíptica em Andromeda"),
]


def messier_entries() -> list[dict]:
    """Devolve o catálogo Messier como lista de dicionários normalizados."""
    return [
        {
            "name": name,
            "ra": ra,
            "dec": dec,
            "magnitude": mag,
            "size_arcmin": size,
            "category": category,
            "description": description,
        }
        for name, ra, dec, mag, size, category, description in MESSIER_CATALOG
    ]


def classify_target(magnitude: float | None) -> str:
    """Classifica um alvo pelo meio de observação ideal consoante a magnitude.

    - ``olho_nu``: magnitude aparente melhor (menor) que 6.0;
    - ``binoculos``: até magnitude 10.0;
    - ``telescopio``: restantes objetos com magnitude conhecida;
    - ``desconhecido``: sem informação de magnitude.
    """
    if magnitude is None:
        return "desconhecido"
    if magnitude < NUDE_EYE_LIMIT:
        return "olho_nu"
    if magnitude < BINOCULAR_LIMIT:
        return "binoculos"
    return "telescopio"


# Estrela de referência do planeador: Polaris, circumpolar e útil como âncora
# de orientação (o catálogo Messier não contém estrelas).
_POLARIS = ("Polaris", 2.530, 89.264)


def planner_catalog() -> list[dict]:
    """Catálogo do planeador de sessão: os 110 Messier + Polaris.

    Fallback estático quando a tabela ``CelestialObject`` está vazia; o
    planeador prefere a base de dados quando tem objetos registados. As
    entradas seguem o mesmo formato do antigo ``CATALOG`` (``name``/``ra``
    em horas/``dec`` em graus) para o código do planeador não mudar.
    """
    return [
        {"name": name, "ra": ra, "dec": dec}
        for name, ra, dec, _mag, _size, _category, _desc in MESSIER_CATALOG
    ] + [{"name": _POLARIS[0], "ra": _POLARIS[1], "dec": _POLARIS[2]}]


# Planetas relevantes para o painel "Esta Noite" (chaves do kernel DE440).
PLANET_TARGETS = [
    ("Vénus", "venus barycenter"),
    ("Marte", "mars barycenter"),
    ("Júpiter", "jupiter barycenter"),
    ("Saturno", "saturn barycenter"),
    ("Úrano", "uranus barycenter"),
    ("Neptuno", "neptune barycenter"),
]


def normalize_target_name(name: str) -> str:
    """Normaliza um nome de alvo para correspondência com o catálogo.

    Remove prefixos comuns ("messier"), espaços e pontuação, e converte
    para maiúsculas, permitindo cruzar nomes de galeria com o catálogo.
    """
    text = (name or "").strip().lower()
    text = re.sub(r"^(messier|m)\s*", "", text)
    text = re.sub(r"[^a-z0-9]", "", text)
    return text


def messier_lookup() -> dict[str, dict]:
    """Mapa de nome normalizado -> entrada Messier para cruzamento rápido."""
    return {normalize_target_name(entry["name"]): entry for entry in messier_entries()}


# Extração do número Messier a partir de um nome de alvo: exige o prefixo
# "M"/"messier" (com espaço opcional) para não colidir com designações de
# asteroides ("1 Ceres") ou com números soltos. Aceita texto adicional
# ("M42 Orion Nebula") e a forma com espaço interno ("M 31").
_MESSIER_DESIGNATION_RE = re.compile(r"^\s*(?:messier|m)\s*(\d{1,3})\b", re.IGNORECASE)


def resolve_messier(target: str) -> dict | None:
    """Resolve um nome de alvo para uma entrada do catálogo Messier.

    Devolve a entrada normalizada (``name``/``ra``/``dec``/``magnitude``/...)
    ou ``None`` quando o alvo não corresponde a um dos 110 objetos Messier.
    É a fonte única usada pelo resolver das efemérides para objetos de céu
    profundo fixos, evitando que um "M13" escorregue para o download de 91 MB
    do catálogo MPC.
    """
    match = _MESSIER_DESIGNATION_RE.match((target or "").strip())
    if match is None:
        return None
    number = int(match.group(1))
    if not 1 <= number <= 110:
        return None
    return messier_lookup().get(str(number))
