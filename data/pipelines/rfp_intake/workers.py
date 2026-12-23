"""Workers departamentales para el pipeline de RFP.

Cada worker recibe el texto completo de la RFP y extrae la información
relevante para su departamento (BRIEFING §5).

Departamentos definidos en CONTEXT.es.md:
  - revenue: Revenue Cycle (Tom Callahan) — destinatario principal
  - clinical: Clinical Operations (Dr. Marcus Reid)
  - compliance: Compliance & Regulatory (Claire Whitfield)

Cada worker devuelve un DepartmentSection con:
  - department_id: identificador del departamento
  - key_aspects: lista de aspectos relevantes detectados
  - contains_phi: si el texto contiene PHI
  - summary: resumen conciso (< 200 palabras)
  - confidence: nivel de confianza (0.0 - 1.0)
"""

from __future__ import annotations

import logging
import re
from typing import List, Optional

from services.rfp_intake.models import DepartmentSection

LOGGER = logging.getLogger("healthcore.rfp_intake.workers")

# ─── PHI Patterns (compartido entre workers) ──────────────────────────────────

PHI_PATTERNS: List[str] = [
    # Nombres con DOB
    r"(?:name|patient|employee|worker).{0,20}(?:dob|date\s+of\s+birth|born)",
    # SSN
    r"\b\d{3}-\d{2}-\d{4}\b",
    # MRN (medical record number)
    r"\b(?:mrn|medical\s+record\s+number|chart\s+#?)\s*:?\s*[A-Z]{0,5}-\d{3,}",
    # ICD codes
    r"\b(?:icd[-\s]?10|diagnosis\s+code)[:\s]*[A-Z]\d{2}\.",
    # Specific named patients
    r"\b(?:patient|case)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\s+\([A-Z]",
    # Prescriptions with dosages
    r"\b(?:prescribed|medication|ibuprofen|albuterol)\s+\w+\s+\d+\s*(?:mg|mcg|ml)",
]

# ─── Department keyword dictionaries ──────────────────────────────────────────

REVENUE_KEYWORDS: List[str] = [
    "budget", "presupuesto", "pricing", "cost", "costo", "contract term",
    "plazo del contrato", "annual", "anual", "renewal", "renovación",
    "payment", "pago", "invoice", "factura", "insurance", "seguro",
    "liability", "responsabilidad", "coverage", "cobertura",
    "billing", "facturación", "rate", "tarifa", "fee", "honorario",
    "financial", "financiero", "revenue", "ingreso", "quote",
]

CLINICAL_KEYWORDS: List[str] = [
    "nurse practitioner", "enfermero", "physician", "médico",
    "clinical", "clínico", "treatment", "tratamiento", "diagnosis",
    "diagnóstico", "screening", "examen", "assessment", "evaluación",
    "therapy", "terapia", "mental health", "salud mental",
    "occupational health", "salud ocupacional", "vaccination",
    "vacunación", "wellness", "bienestar", "ergonomic", "ergonomía",
    "injury", "lesión", "rehabilitation", "rehabilitación",
    "telemedicine", "telemedicina", "primary care",
    "health education", "health promotion", "prevention",
]

COMPLIANCE_KEYWORDS: List[str] = [
    "hipaa", "phi", "privacy", "privacidad", "confidential",
    "confidencial", "baa", "business associate", "dpa",
    "data processing", "protección de datos", "gdpr",
    "compliance", "cumplimiento", "regulatory", "regulatorio",
    "cqc", "care quality commission", "osha", "licensing",
    "licencia", "certification", "certificación", "audit",
    "auditoría", "record keeping", "data protection",
    "consent", "consentimiento", "ethics", "ética",
    "sla", "service level", "level agreement",
]


def revenue_worker(text: str, full_text_for_phi: str) -> DepartmentSection:
    """Revenue Cycle worker: aspectos financieros y comerciales."""
    text_lower = text.lower()
    aspects = []
    contains_phi = _check_phi(full_text_for_phi)

    found_keywords = [kw for kw in REVENUE_KEYWORDS if kw in text_lower]
    if found_keywords:
        aspects.append({
            "category": "keywords_detectados",
            "keywords": found_keywords[:10],
        })

    # Budget ranges
    budget_matches = re.findall(r'\$[\d,]+(?:\s*-\s*\$?[\d,]+)?(?:\s*(?:USD|GBP|EUR))?', text)
    if budget_matches:
        aspects.append({
            "category": "rango_presupuesto",
            "matches": budget_matches[:3],
        })

    # Contract term
    term_match = re.search(r'(\d+)\s*(month|year|año|mes)', text_lower, re.IGNORECASE)
    if term_match:
        aspects.append({
            "category": "plazo_contrato",
            "value": f"{term_match.group(1)} {term_match.group(2)}",
        })

    summary = _build_summary("Revenue Cycle", found_keywords, aspects)

    return DepartmentSection(
        department_id="revenue",
        key_aspects=aspects,
        contains_phi=contains_phi,
        summary=summary,
        confidence=min(0.5 + 0.1 * min(len(found_keywords), 5), 0.95),
    )


def clinical_worker(text: str, full_text_for_phi: str) -> DepartmentSection:
    """Clinical Operations worker: aspectos clínicos y de servicio."""
    text_lower = text.lower()
    aspects = []
    contains_phi = _check_phi(full_text_for_phi)

    found_keywords = [kw for kw in CLINICAL_KEYWORDS if kw in text_lower]
    if found_keywords:
        aspects.append({
            "category": "servicios_solicitados",
            "keywords": found_keywords[:10],
        })

    # Staffing requirements
    staffing = re.findall(
        r'(?:nurse|physician|doctor|clinical|provider|staff).{0,30}(?:day|week|hour|full.time|part.time|licensed)',
        text_lower,
    )
    if staffing:
        aspects.append({
            "category": "requisitos_staff",
            "matches": [s.strip() for s in staffing[:3]],
        })

    # Coverage population
    pop_match = re.search(
        r'(?:employees?|students?|population|covered\s+lives|workforce).{0,30}(\d[\d,]+)',
        text,
        re.IGNORECASE,
    )
    if pop_match:
        aspects.append({
            "category": "poblacion_cubierta",
            "value": pop_match.group(1).strip(),
        })

    summary = _build_summary("Clinical Operations", found_keywords, aspects)

    return DepartmentSection(
        department_id="clinical",
        key_aspects=aspects,
        contains_phi=contains_phi,
        summary=summary,
        confidence=min(0.5 + 0.1 * min(len(found_keywords), 5), 0.95),
    )


def compliance_worker(text: str, full_text_for_phi: str) -> DepartmentSection:
    """Compliance worker: aspectos regulatorios y de cumplimiento."""
    text_lower = text.lower()
    aspects = []
    contains_phi = _check_phi(full_text_for_phi)

    found_keywords = [kw for kw in COMPLIANCE_KEYWORDS if kw in text_lower]
    if found_keywords:
        aspects.append({
            "category": "requisitos_regulatorios",
            "keywords": found_keywords[:10],
        })

    # Jurisdiction-specific
    if "cqc" in text_lower or "care quality commission" in text_lower:
        aspects.append({
            "category": "jurisdiccion",
            "value": "UK — CQC registration required",
        })
    if "osha" in text_lower:
        aspects.append({
            "category": "regulacion",
            "value": "US — OSHA compliance required",
        })

    # HIPAA mentions
    if "hipaa" in text_lower:
        aspects.append({
            "category": "regulacion",
            "value": "HIPAA compliance required — BAA needed",
        })

    # GDPR / DPA
    if "gdpr" in text_lower or "dpa" in text_lower or "data processing" in text_lower:
        aspects.append({
            "category": "proteccion_datos",
            "value": "UK GDPR / DPA required",
        })

    summary = _build_summary("Compliance", found_keywords, aspects)

    return DepartmentSection(
        department_id="compliance",
        key_aspects=aspects,
        contains_phi=contains_phi,
        summary=summary,
        confidence=min(0.5 + 0.1 * min(len(found_keywords), 5), 0.95),
    )


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _check_phi(text: str) -> bool:
    """Detecta PHI (Protected Health Information) en el texto."""
    text_lower = text.lower()
    for pattern in PHI_PATTERNS:
        if re.search(pattern, text_lower, re.IGNORECASE):
            LOGGER.info("PHI detectado con patrón: %s", pattern)
            return True

    # Detección adicional: patrones combinados de paciente
    # (nombre + diagnóstico + tratamiento)
    patient_indicators = 0
    for term in ["diagnosis", "diagnóstico", "treatment", "tratamiento",
                 "date of birth", "patient", "paciente", "clinical records"]:
        if term in text_lower:
            patient_indicators += 1

    if patient_indicators >= 2:
        LOGGER.info("PHI detectado: %d indicadores clínicos", patient_indicators)
        return True

    return False


def _build_summary(dept_name: str, keywords: list, aspects: list) -> str:
    """Construye un resumen legible para el DepartmentSection."""
    if not keywords:
        return f"{dept_name}: No se detectaron aspectos relevantes."

    categories = [a.get("category", "").replace("_", " ") for a in aspects]
    summary_parts = [f"{dept_name}: {len(keywords)} keywords detectadas."]
    if categories:
        summary_parts.append(f"Categorías: {', '.join(categories)}.")
    summary_parts.append(f"Keywords principales: {', '.join(keywords[:5])}.")

    return " ".join(summary_parts)


def run_all_workers(text: str) -> List[DepartmentSection]:
    """Ejecuta todos los workers departamentales.

    Args:
        text: Texto completo de la RFP.

    Returns:
        Lista de DepartmentSection (uno por departamento).
    """
    LOGGER.info("Ejecutando workers departamentales...")
    sections = [
        revenue_worker(text, text),
        clinical_worker(text, text),
        compliance_worker(text, text),
    ]
    LOGGER.info(
        "Workers completados: %d secciones, PHI=%s",
        len(sections),
        any(s.contains_phi for s in sections),
    )
    return sections