"""Cálculo de métricas de legibilidad para el pipeline de RFP.

Usa py-readability-metrics para calcular:
  - Flesch Reading Ease (0-100, más alto = más legible)
  - Dale-Chall Readability Score (suma de palabras difíciles)

Estos scores ayudan a Revenue Cycle a evaluar la complejidad
de la RFP y planificar recursos para la respuesta.
"""

from __future__ import annotations

import logging
from typing import Dict, Optional

LOGGER = logging.getLogger("healthcore.rfp_intake.readability")


def compute_readability(text: str, lang: str = "en") -> Dict[str, Optional[float]]:
    """Calcula métricas de legibilidad para un texto.

    Args:
        text: Texto plano a analizar.
        lang: Código de idioma (por defecto 'en').

    Returns:
        Diccionario con scores de legibilidad:
          - flesch_reading_ease: float (0-100) o None si error
          - dale_chall_score: float o None si error
          - word_count: int
    """
    result = {
        "flesch_reading_ease": None,
        "dale_chall_score": None,
        "word_count": len(text.split()),
    }

    if not text.strip():
        return result

    try:
        from readability import Readability

        rd = Readability(text)

        try:
            flesch = rd.flesch()
            result["flesch_reading_ease"] = round(flesch.score, 1)
        except Exception:
            LOGGER.warning("Flesch score no disponible", exc_info=True)

        try:
            dale = rd.dale_chall()
            result["dale_chall_score"] = round(dale.score, 1)
        except Exception:
            LOGGER.warning("Dale-Chall score no disponible", exc_info=True)

    except ImportError:
        LOGGER.error("py-readability-metrics no está instalado")
    except Exception as exc:
        LOGGER.error("Error calculando legibilidad: %s", exc)

    LOGGER.debug(
        "Readability: flesch=%s, dale_chall=%s, words=%d",
        result["flesch_reading_ease"],
        result["dale_chall_score"],
        result["word_count"],
    )
    return result