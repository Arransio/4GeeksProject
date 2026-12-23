"""Clasificador de documentos del pipeline de RFP.

Determina si un documento es una RFP válida según 3 criterios (BRIEFING §4):

  (a) ¿Solicita un servicio que HealthCore pueda proveer?
  (b) ¿Hay un cliente institucional identificable?
  (c) ¿Propone una relación contractual / comercial?

Necesita al menos 2/3 para clasificar como RFP válida.

También extrae metadatos básicos del documento para alimentar
el resto del pipeline.
"""

from __future__ import annotations

import logging
import re
from typing import List, Optional, Tuple

from services.rfp_intake.models import Ticket, RFPMetadata

LOGGER = logging.getLogger("healthcore.rfp_intake.classifier")

# ─── Palabras clave por categoría ─────────────────────────────────────────────

# HealthCore services (de CONTEXT.es.md)
HEALTHCORE_SERVICES = [
    "occupational health", "salud ocupacional", "wellness", "bienestar",
    "workplace health", "employee health", "salud laboral",
    "health screening", "examen médico", "biometric", "biométrico",
    "ergonomic", "ergonomía", "injury prevention", "prevención de lesiones",
    "mental health", "salud mental", "vaccination", "vacunación",
    "telemedicine", "telemedicina", "nurse practitioner", "enfermero",
    "primary care", "atención primaria", "health assessment",
    "risk assessment", "evaluación de riesgo", "clinical service",
    "student health", "student clinic", "on-site clinic",
    "referral network", "red de referencia", "occupational medicine",
    "fitness for duty", "examen de ingreso", "drug testing",
    "health program", "programa de salud",
]

CLIENT_INDICATORS = [
    "company", "empresa", "corporation", "corporación", "inc",
    "ltd", "llc", "university", "universidad", "college",
    "organization", "organización", "institution", "institución",
    "manufacturing", "manufacturera", "logistics", "logística",
    "school", "school district", "district",
]

CONTRACTUAL_INDICATORS = [
    "request for proposal", "rfp", "solicitud de propuesta",
    "proposal", "propuesta", "budget", "presupuesto",
    "contract", "contrato", "term", "plazo", "pricing",
    "cost", "costo", "bid", "licitación", "procurement",
    "service agreement", "acuerdo de servicio", "partnership",
    "asociación", "baa", "business associate agreement",
    "hipaa", "dpa", "data processing agreement",
    "insurance", "seguro", "liability", "responsabilidad",
    "evaluation criteria", "criterios de evaluación",
]

REJECTION_PATTERNS = [
    # Vendor pitches / product brochures
    r"\b(product brochure|product catalog|demo|trial|subscription)\b",
    r"\b(our platform|our solution|our product|schedule a demo)\b",
    r"\b(enterprise sales|sales representative|book a meeting)\b",
    # Internal memos
    r"\b(internal memo|meeting minutes|staff meeting|agenda)\b",
    # Invoices
    r"\b(invoice|bill|payment due|amount due|past due)\b",
]


# ─── Clasificación ────────────────────────────────────────────────────────────

def classify_document(text: str) -> Tuple[bool, dict]:
    """Clasifica un documento como RFP válida o no.

    Args:
        text: Texto plano del documento.

    Returns:
        Tupla (es_valido, resumen) donde resumen contiene:
          - criteria: dict con (a, b, c) y sus scores
          - score: int (0-3)
          - rejection_reason: str o None
          - is_ehr_vendor_pitch: bool (caso especial)
    """
    text_lower = text.lower()

    # Detectar rechazos rápidos (vendor pitches, etc.)
    rejection_matches = []
    for pattern in REJECTION_PATTERNS:
        matches = re.findall(pattern, text_lower)
        if matches:
            rejection_matches.extend(matches)

    es_ehr_pitch = bool(
        re.search(r"\b(ehr|electronic health record|emr|clinical documentation|fhir)\b", text_lower)
        and re.search(r"\b(demo|subscription|platform|sales)\b", text_lower)
    )

    # Criterio (a): ¿Solicita servicios de HealthCore?
    criterion_a_score = sum(
        1 for kw in HEALTHCORE_SERVICES
        if kw.lower() in text_lower
    )
    criterion_a = criterion_a_score >= 2  # al menos 2 keywords

    # Criterio (b): ¿Cliente institucional identificable?
    criterion_b_score = sum(
        1 for kw in CLIENT_INDICATORS
        if kw.lower() in text_lower
    )
    # Buscar nombre de organización (patrón: palabras capitalizadas antes de indicadores)
    org_names = _find_organization_names(text)
    criterion_b = criterion_b_score >= 1 or len(org_names) > 0

    # Criterio (c): ¿Propone relación contractual?
    criterion_c_score = sum(
        1 for kw in CONTRACTUAL_INDICATORS
        if kw.lower() in text_lower
    )
    criterion_c = criterion_c_score >= 2

    score = sum([criterion_a, criterion_b, criterion_c])
    es_valida = score >= 2 and not es_ehr_pitch

    resumen = {
        "criteria": {
            "a_solicita_servicio": criterion_a,
            "a_score": criterion_a_score,
            "b_cliente_identificable": criterion_b,
            "b_score": criterion_b_score,
            "c_relacion_contractual": criterion_c,
            "c_score": criterion_c_score,
        },
        "score": score,
        "es_valida": es_valida,
        "es_ehr_pitch": es_ehr_pitch,
        "org_names": org_names,
        "rejection_matches": rejection_matches,
        "rejection_reason": _rejection_reason(es_valida, es_ehr_pitch, score),
    }

    LOGGER.info(
        "Clasificación: válida=%s, score=%d/3, ehr_pitch=%s, orgs=%s",
        es_valida, score, es_ehr_pitch, org_names,
    )
    return es_valida, resumen


def _find_organization_names(text: str) -> List[str]:
    """Encuentra posibles nombres de organización en el texto.

    Busca patrones como "X Inc.", "X Corporation", "X Ltd.",
    o líneas con direcciones/postal codes / países.
    NOTA: Usa [ \t] en vez de \\s para no cruzar saltos de línea.
    """
    names = set()

    # Patrones comunes: "X Inc.", "X Ltd", "X LLC", "X Corporation", "X Corp"
    patterns = [
        r"([A-Z][A-Za-z0-9][A-Za-z0-9 &'-]*)(?:Inc\.|Ltd\.?|LLC|Corporation|Corp\.)",
        r"([A-Z][A-Za-z0-9][A-Za-z0-9 &'-]*University)",
        r"([A-Z][A-Za-z0-9][A-Za-z0-9 &'-]*School\s+District)",
    ]
    for pat in patterns:
        for m in re.finditer(pat, text):
            names.add(m.group(1).strip())

    return list(names)


def _rejection_reason(es_valida: bool, es_ehr_pitch: bool, score: int) -> Optional[str]:
    """Genera un mensaje de rechazo si corresponde."""
    if es_valida:
        return None
    if es_ehr_pitch:
        return "Documento clasificado como pitch de proveedor/vendedor (EHR/platform), no como RFP"
    if score == 0:
        return "El documento no cumple ninguno de los criterios mínimos de RFP"
    if score == 1:
        return "El documento cumple solo 1 de 3 criterios (mínimo requerido: 2)"
    return "El documento fue clasificado como no válido"


# ─── Extracción de metadatos ─────────────────────────────────────────────────

def extract_metadata(text: str) -> dict:
    """Extrae metadatos básicos del texto de la RFP.

    Returns:
        Diccionario con posibles campos para RFPMetadata.
    """
    text_lower = text.lower()
    metadata = {}

    # Cliente
    orgs = _find_organization_names(text)
    metadata["client_name"] = orgs[0] if orgs else None

    # País
    country_map = {
        "united states": "US",
        "usa": "US",
        "u.s.": "US",
        "united kingdom": "UK",
        "uk": "UK",
        "england": "UK",
        "canada": "CA",
        "mexico": "MX",
    }
    for name, code in country_map.items():
        if name in text_lower:
            metadata["client_country"] = code
            break

    # Moneda
    if "gbp" in text_lower or "£" in text:
        metadata["currency"] = "GBP"
    elif "usd" in text_lower or "$" in text:
        metadata["currency"] = "USD"
    elif "eur" in text_lower or "€" in text:
        metadata["currency"] = "EUR"

    # Budget ranges
    # Buscar montos explícitos con símbolo $ o palabras como "budget", "pricing"
    budget_matches = re.findall(r'\$([0-9,]+(?:\.[0-9]+)?)\s*(?:k|000|million|M|m)?', text)
    budget_matches2 = re.findall(r'(?:budget|pricing|cost|annual)\s*(?:of|:|\s)\s*\$?([0-9,]+(?:\.[0-9]+)?)', text.lower())
    budget_numbers = []
    for b in budget_matches + budget_matches2:
        try:
            val = float(b.replace(",", ""))
            if 1000 <= val <= 10000000:
                budget_numbers.append(val)
        except ValueError:
            pass

    if budget_numbers:
        metadata["budget_range_low"] = min(budget_numbers)
        metadata["budget_range_high"] = max(budget_numbers)

    LOGGER.debug("Metadatos extraídos: %s", metadata)
    return metadata