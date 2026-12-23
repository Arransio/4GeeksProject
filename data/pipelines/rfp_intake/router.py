"""Router: prepara el artifact de handoff para la Parte 2 del Hito 9.

Genera un artifact estructurado con todo el análisis consolidado
para que el sistema de handoff (Parte 2) lo consuma.

El artifact incluye:
  - Metadata del ticket y estado
  - Resumen ejecutivo con recomendaciones
  - Análisis departamental completo
  - Alertas de compliance
  - Documento original en markdown
"""

from __future__ import annotations

import json
import logging
from typing import Dict, Optional

from services.rfp_intake.models import (
    Ticket, RFPMetadata, DepartmentSection, ComplianceFlag, PipelineResult,
)

LOGGER = logging.getLogger("healthcore.rfp_intake.router")


def build_handoff_artifact(
    result: PipelineResult,
    executive_summary: Optional[Dict] = None,
    markdown_text: Optional[str] = None,
) -> Dict:
    """Construye el artifact de handoff para la Parte 2.

    Args:
        result: PipelineResult completo del pipeline.
        executive_summary: Resumen ejecutivo del synthesizer (opcional).
        markdown_text: Versión markdown del documento original (opcional).

    Returns:
        Diccionario con el artifact completo serializable a JSON.
    """
    artifact = {
        "schema_version": "1.0",
        "pipeline": "rfp_intake",
        "part": 1,
        "ticket": {
            "ticket_id": result.ticket.ticket_id,
            "rfp_id": result.ticket.rfp_id,
            "status": result.ticket.status,
            "classification_summary": result.ticket.classification_summary,
        },
        "metadata": {
            "client_name": result.metadata.client_name if result.metadata else None,
            "client_country": result.metadata.client_country if result.metadata else None,
            "program_type": result.metadata.program_type if result.metadata else None,
            "covered_population": result.metadata.covered_population if result.metadata else None,
            "deadline": str(result.metadata.deadline) if result.metadata and result.metadata.deadline else None,
            "budget_range": (
                f"{result.metadata.budget_range_low}-{result.metadata.budget_range_high} {result.metadata.currency}"
                if result.metadata and result.metadata.budget_range_low
                else None
            ),
            "readability": {
                "flesch": result.metadata.readability_flesch if result.metadata else None,
                "dale_chall": result.metadata.readability_dale_chall if result.metadata else None,
                "word_count": result.metadata.word_count if result.metadata else None,
            } if result.metadata else None,
        },
        "department_analysis": [
            {
                "department_id": s.department_id,
                "summary": s.summary,
                "key_aspects": s.key_aspects,
                "contains_phi": s.contains_phi,
                "confidence": s.confidence,
            }
            for s in result.department_sections
        ],
        "compliance_flags": [
            {
                "flag_type": f.flag_type,
                "severity": f.severity,
                "description": f.description,
            }
            for f in result.compliance_flags
        ],
        "executive_summary": executive_summary or {},
        "markdown_text": markdown_text or None,
    }

    LOGGER.info(
        "Artifact de handoff preparado para ticket %s (%d departamentos, %d flags)",
        result.ticket.ticket_id,
        len(result.department_sections),
        len(result.compliance_flags),
    )
    return artifact