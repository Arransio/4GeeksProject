"""Compliance checker: detecta alertas críticas en la RFP.

Reglas fijas del BRIEFING §7 (árbitro, no negociación LLM):

  1. phi-detected:          Si algún worker detecta PHI → severidad 'critical'
  2. baa-dpa-mismatch:       Cliente US sin mención de BAA + HIPAA → 'warning'
                             Cliente UK sin mención de DPA + GDPR → 'warning'
  3. capacity-vs-population: Población > 5000 sin mención de capacidad → 'info'
"""

from __future__ import annotations

import logging
import re
from typing import List

from services.rfp_intake.models import ComplianceFlag, DepartmentSection

LOGGER = logging.getLogger("healthcore.rfp_intake.compliance_checker")


def check_compliance(
    text: str,
    department_sections: List[DepartmentSection],
    metadata: dict,
) -> List[ComplianceFlag]:
    """Ejecuta todas las reglas de compliance.

    Args:
        text: Texto completo de la RFP.
        department_sections: Resultados de los workers departamentales.
        metadata: Metadatos extraídos (client_country, currency, etc.).

    Returns:
        Lista de ComplianceFlag detectados.
    """
    flags: List[ComplianceFlag] = []
    text_lower = text.lower()
    country = (metadata.get("client_country") or "").upper()

    # ── Regla 1: PHI detectado ──────────────────────────────────────────
    if any(section.contains_phi for section in department_sections):
        flags.append(ComplianceFlag(
            flag_type="phi-detected",
            severity="critical",
            description="Documento contiene datos de pacientes (PHI). "
                        "Se requiere manejo especializado y revisión de Cumplimiento.",
        ))
        LOGGER.warning("FLAG: phi-detected (critical)")

    # ── Regla 2: BAA/DPA mismatch ───────────────────────────────────────
    if country == "US" or country is None:
        # Cliente estadounidense: debe mencionar BAA o HIPAA
        has_baa = bool(re.search(r"\bbaa\b|business\s+associate", text_lower))
        has_hipaa = "hipaa" in text_lower
        if not has_baa and not has_hipaa:
            flags.append(ComplianceFlag(
                flag_type="baa-dpa-mismatch",
                severity="info",
                description="Cliente en EE.UU. pero no se menciona BAA ni HIPAA. "
                            "Puede requerir acuerdo estándar.",
            ))
    elif country == "UK":
        has_dpa = bool(re.search(r"\bdpa\b|data\s+processing|data\s+protection", text_lower))
        has_gdpr = "gdpr" in text_lower or "uk gdpr" in text_lower
        if not has_dpa and not has_gdpr:
            flags.append(ComplianceFlag(
                flag_type="baa-dpa-mismatch",
                severity="warning",
                description="Cliente en Reino Unido sin mención de DPA ni UK GDPR. "
                            "Revisar con Compliance antes de proceder.",
            ))

    # ── Regla 3: Capacidad vs población ─────────────────────────────────
    pop_match = re.search(
        r'(?:employees?|students?|population|covered\s+lives|workforce).{0,30}(\d[\d,]+)',
        text,
        re.IGNORECASE,
    )
    if pop_match:
        try:
            population = int(pop_match.group(1).replace(",", ""))
            if population > 5000:
                flags.append(ComplianceFlag(
                    flag_type="capacity-vs-population",
                    severity="info",
                    description=f"Población estimada de {population:,} personas. "
                                "Verificar capacidad operativa de HealthCore.",
                ))
        except ValueError:
            pass

    LOGGER.info("Compliance check: %d flag(s) detectados", len(flags))
    return flags