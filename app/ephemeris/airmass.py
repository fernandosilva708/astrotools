# SPDX-License-Identifier: GPL-2.0-only
"""Masa de aire: espessura óptica da atmosfera ao longo da linha de visão.

Para um astrónomo amador a masa de aire mede quantas vezes a coluna de
atmosfera vertical "cabe" entre o observador e o alvo: quanto menor, menos
turbulência, absorção e extinção — alvo de observação de melhor qualidade.
Na vertical (altitude 90°) vale 1,00; no horizonte tende para ~38.

Usa a fórmula empírica de Kasten & Young (1989), válida de -0,4° a 90° de
altitude (o erro é < 0,1% acima de 10°), muito mais precisa que o
aproximado ``sec(z) = 1/sin(h)``, que diverge perto do horizonte.
"""

from __future__ import annotations

import math

# Altitude mínima (graus) para a fórmula ser válida; abaixo disso a masa de
# aire não tem significado físico (o alvo está abaixo do horizonte).
_MIN_ALTITUDE_DEGREES = -0.4


def airmass(altitude_deg: float) -> float | None:
    """Masa de aire para uma altitude em graus; ``None`` abaixo do horizonte.

    Fórmula de Kasten & Young (1989):

        X = 1 / (sin h + 0.50572 · (h + 6.07995)⁻¹·⁶³⁶⁴)

    com ``h`` em graus. Devolve ``None`` quando ``altitude_deg`` está abaixo
    do limite de validade (o chamador omite o campo, degradação graciosa).
    """
    if altitude_deg < _MIN_ALTITUDE_DEGREES:
        return None
    h = math.radians(altitude_deg)
    denominator = math.sin(h) + 0.50572 * (altitude_deg + 6.07995) ** -1.6364
    if denominator <= 0:
        return None
    return 1.0 / denominator
