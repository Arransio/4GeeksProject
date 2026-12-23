"""Synthesizer: consolida el análisis para Revenue Cycle (Tom Callahan).

Toma los resultados de todos los workers y genera:
  - Un resumen ejecutivo consolidado (< 300 palabras)
  - Recomendaciones priorizadas
  - Estimación de complejidad
  - Identificación de riesgos clave

Este resumen es el artifact principal para el handoff a Revenue Cycle.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from services.rfp_intake.models import (
    Ticket, RFPMetadata, DepartmentSection, ComplianceFlag,
)

LOGGER = logging.getLogger("healthcore.rfp_intake.synthesizer")


def synthesize(
    ticket: Ticket,
    metadata: Optional[RFPMetadata],
    department_sections: List[DepartmentSection],
    compliance_flags: List[ComplianceFlag],
) -> Dict:
    """Genera el resumen ejecutivo consolidado para Revenue Cycle.

    Args:
        ticket: Ticket del pipeline.
        metadata: Metadatos extraídos de la RFP.
        department_sections: Resultados de workers departamentales.
        compliance_flags: Alertas de compliance.

    Returns:
        Diccionario con el resumen estructurado.
    """
    dept_map: Dict[str, DepartmentSection] = {
        s.department_id: s for s in department_sections
    }

    # ── Resumen ejecutivo ────────────────────────────────────────────
    summary_parts = []
    if metadata and metadata.client_name:
        summary_parts.append(f"Cliente: {metadata.client_name}")
    if metadata and metadata.client_country:
        summary_parts.append(f"País: {metadata.client_country}")
    if metadata and metadata.program_type:
        summary_parts.append(f"Programa: {metadata.program_type}")

    if dept_map.get("revenue"):
        rx = dept_map["revenue"]
        if rx.key_aspects:
            summary_parts.append(f"Aspectos financieros detectados: {len(rx.key_aspects)}")

    if dept_map.get("clinical"):
        cl = dept_map["clinical"]
        if cl.summary:
            summary_parts.append(f"Clinical: {cl.summary[:120]}...")

    if dept_map.get("compliance"):
        cp = dept_map["compliance"]
        if cp.contains_phi:
            summary_parts.append("⚠️ CONTIENE PHI — Manejo especial requerido")

    executive_summary = " | ".join(summary_parts) if summary_parts else \
        "No se pudieron extraer datos estructurados."

    # ── Recomendaciones ──────────────────────────────────────────────
    recommendations = []
    for flag in compliance_flags:
        if flag.severity == "critical":
            recommendations.append({
                "priority": "ALTA",
                "action": flag.description,
            })
        elif flag.severity == "warning":
            recommendations.append({
                "priority": "MEDIA",
                "action": flag.description,
            })
        else:
            recommendations.append({
                "priority": "BAJA",
                "action": flag.description,
            })

    if not recommendations:
        recommendations.append({
            "priority": "INFO",
            "action": "Sin alertas de compliance. Revisión estándar.",
        })

    # ── Complejidad estimada ─────────────────────────────────────────
    complexity_factors = 0
    if metadata and metadata.readability_flesch is not None:
        if metadata.readability_flesch < 30:
            complexity_factors += 1  # texto muy técnico
    if metadata and metadata.word_count and metadata.word_count > 2000:
        complexity_factors += 1  # documento largo
    if any(s.contains_phi for s in department_sections):
        complexity_factors += 2  # PHI = alta complejidad
    if metadata and metadata.budget_range_high and metadata.budget_range_high > 500000:
        complexity_factors += 1  # presupuesto alto

    if complexity_factors <= 1:
        complexity = "baja"
    elif complexity_factors <= 3:
        complexity = "media"
    else:
        complexity = "alta"

    return {
        "ticket_id": ticket.ticket_id,
        "status": ticket.status,
        "executive_summary": executive_summary[:500],
        "recommendations": recommendations,
        "estimated_complexity": complexity,
        "compliance_flags_count": len(compliance_flags),
        "departments_analyzed": [s.department_id for s in department_sections if s.confidence > 0],
    }