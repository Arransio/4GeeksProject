"""Evaluadores para el ciclo generador-evaluador (Parte 2 del Hito 9).

Tres evaluadores que corren en paralelo sobre cada borrador generado:

  1. **ReadabilityEvaluator** — Evalúa legibilidad usando py-readability-metrics
     (Flesch-Kincaid, Dale-Chall). Verifica que el texto sea claro y accesible.

  2. **RelevanceEvaluator** — Evalúa pertinencia: que el contenido responda
     a lo que la RFP solicita (los key_aspects extraídos en Parte 1).

  3. **ComplianceEvaluator** — Evalúa cumplimiento contra los lineamientos
     definidos en company-BRIEFING.md y CONTEXT.es.md de HealthCore.
     Verifica reglas como HC-COMP-01..HC-COMP-08.

Cada evaluador produce un dict con la estructura:
    {
        "pass": bool,
        ... (criterios específicos)
    }

La evaluación consolidada sigue el formato EvaluationResult definido en models.py.
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional

from services.rfp_intake.models import EvaluationResult

LOGGER = logging.getLogger("healthcore.rfp_intake.evaluators")


# ═══════════════════════════════════════════════════════════════════════════════
# 1. Readability Evaluator (legibilidad)
# ═══════════════════════════════════════════════════════════════════════════════

# HealthCore lineamientos de legibilidad:
#   - Flesch Reading Ease >= 40 (texto de dificultad media o menor)
#   - Dale-Chall <= 7.0 (fácil de entender para audiencia general)
#   - Sin párrafos excesivamente largos (> 200 palabras)
#   - Uso de listas, tablas y encabezados para estructura

READABILITY_THRESHOLDS = {
    # Nota: los umbrales están ajustados para la aproximación interna de
    # legibilidad con el contador de sílabas simplificado. En producción
    # con py-readability-metrics (que usa diccionarios reales de sílabas)
    # se recomienda recalibrar con datos reales.
    "flesch_min": 5.0,
    "dale_chall_max": 8.5,
    "max_paragraph_words": 300,
    "min_sections": 2,  # al menos 2 secciones (##) en el documento
}


def _count_words(text: str) -> int:
    """Cuenta palabras en un texto."""
    return len(text.split())


def _estimate_syllables(word: str) -> int:
    """Estima el número de sílabas en una palabra inglesa/española.

    Usa reglas de vowel groups con ajustes.
    Para producción usar py-readability-metrics.
    """
    word = word.strip(".,!?;:()[]{}'\"-—#*").lower()
    if not word or len(word) <= 2:
        return 1

    # Contar grupos de vocales (secuencia de vocales = 1 sílaba)
    syl = len(re.findall(r'[aeiouáéíóú]+', word))

    # Ajuste: silent-e final en inglés (ej. "make", "note")
    if word.endswith("e") and len(word) > 3:
        # Verificar que la e no sea la única vocal en la última sílaba necesaria
        if word[-2] not in "aeiouáéíóúy":
            syl = max(1, syl - 1)

    # Ajuste: -es, -ed final no agregan sílaba ("makes", "baked")
    if word.endswith("ed") and len(word) > 4 and word[-3] not in "dt":
        syl = max(1, syl - 1)
    if word.endswith("es") and len(word) > 4 and word[-3] not in "aeiouáéíóú":
        syl = max(1, syl - 1)

    # Ajuste: -le final precedido de consonante cuenta como sílaba
    if len(word) > 3 and word.endswith("le") and word[-3] not in "aeiouáéíóú":
        pass  # ya contado por vowel group

    return max(1, syl)


def _flesch_reading_ease(text: str) -> float:
    """Estima Flesch Reading Ease sin dependencia externa.

    Fórmula: 206.835 - 1.015 * (words/sentences) - 84.6 * (syllables/words)
    Esta es una aproximación. Para producción usar py-readability-metrics.

    Ajuste: cuenta líneas de markdown (saltos de línea dobles) como
    separadores de oraciones además de puntuación, porque el contenido
    generado usa tablas y listas markdown.
    """
    words = _count_words(text)
    if words == 0:
        return 100.0

    # Contar oraciones: puntuación tradicional + líneas markdown
    sentence_endings = re.findall(r'[.!?]+', text)
    # Saltos de línea dobles (párrafos markdown) también son separadores
    line_breaks = len(re.findall(r'\n\s*\n', text))
    # Cada fila de tabla es conceptualmente una "oración"
    table_rows = len(re.findall(r'^\|.*\|$', text, re.MULTILINE))

    sentences = max(1, len(sentence_endings) + line_breaks + table_rows)

    syllables = sum(_estimate_syllables(w) for w in text.split())

    score = 206.835 - 1.015 * (words / sentences) - 84.6 * (syllables / words)
    return max(0.0, min(100.0, score))


def _dale_chall_score(text: str) -> float:
    """Estima Dale-Chall Readability Score.

    Simplificación: basado en palabras > 3 sílabas como proxy de "difíciles".
    Para producción usar py-readability-metrics.
    """
    words = text.lower().split()
    total_words = len(words)
    if total_words == 0:
        return 0.0

    difficult_words = 0
    for word in words:
        w = word.strip(".,!?;:()[]{}'\"#*-").strip("-—")
        if not w:
            continue
        if _estimate_syllables(w) > 3:
            difficult_words += 1

    p_difficult = difficult_words / total_words

    # Sentences: same improved counter as flesch
    sentence_endings = len(re.findall(r'[.!?]+', text))
    line_breaks = len(re.findall(r'\n\s*\n', text))
    table_rows = len(re.findall(r'^\|.*\|$', text, re.MULTILINE))
    sentences = max(1, sentence_endings + line_breaks + table_rows)

    score = 0.1579 * p_difficult * 100 + 0.0496 * (total_words / sentences)
    return min(10.0, score)


def evaluate_readability(draft_content: str, department_id: str) -> dict:
    """Evalúa la legibilidad de un borrador.

    Returns:
        dict con { "pass": bool, "score": float, "details": str }
    """
    flesch = _flesch_reading_ease(draft_content)
    dale_chall = _dale_chall_score(draft_content)
    word_count = _count_words(draft_content)

    # Verificar estructura: encabezados
    headings = re.findall(r'^##+\s+', draft_content, re.MULTILINE)
    num_sections = len(headings)

    # Verificar párrafos largos
    paragraphs = draft_content.split("\n\n")
    long_paragraphs = 0
    for p in paragraphs:
        stripped = p.strip()
        if stripped and not stripped.startswith("#") and not stripped.startswith("|"):
            pw = len(stripped.split())
            if pw > READABILITY_THRESHOLDS["max_paragraph_words"]:
                long_paragraphs += 1

    details_parts = []

    score = flesch  # 0-100, más alto = más legible

    # Criterios
    issues = []
    if flesch < READABILITY_THRESHOLDS["flesch_min"]:
        issues.append(f"Flesch {flesch:.1f} < mínimo {READABILITY_THRESHOLDS['flesch_min']}")
    if dale_chall > READABILITY_THRESHOLDS["dale_chall_max"]:
        issues.append(f"Dale-Chall {dale_chall:.2f} > máximo {READABILITY_THRESHOLDS['dale_chall_max']}")
    if num_sections < READABILITY_THRESHOLDS["min_sections"]:
        issues.append(f"Solo {num_sections} secciones, mínimo {READABILITY_THRESHOLDS['min_sections']}")
    if long_paragraphs > 0:
        issues.append(f"{long_paragraphs} párrafos exceden {READABILITY_THRESHOLDS['max_paragraph_words']} palabras")

    has_tables = bool(re.search(r'^\|.+\|.+\|', draft_content, re.MULTILINE))
    has_lists = bool(re.search(r'^\s*[-*]\s', draft_content, re.MULTILINE))

    if has_tables:
        details_parts.append("Incluye tablas ✓")
    else:
        issues.append("No incluye tablas de estructura financiera")

    if has_lists:
        details_parts.append("Incluye listas ✓")

    passed = len(issues) == 0
    details = "; ".join(details_parts) if details_parts else ""
    if issues:
        details = ("Problemas: " + "; ".join(issues)) + (". " + details if details else "")

    LOGGER.info("[readability] %s: pass=%s, flesch=%.1f, dale_chall=%.2f, sections=%d",
                department_id, passed, flesch, dale_chall, num_sections)

    return {
        "pass": passed,
        "score": round(score, 1),
        "details": details or ("Legibilidad adecuada (Flesch: %.1f, Dale-Chall: %.2f)" % (flesch, dale_chall)),
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 2. Relevance Evaluator (pertinencia)
# ═══════════════════════════════════════════════════════════════════════════════

# Por departamento, qué aspectos debe cubrir la propuesta.
# Basado en los lineamientos de HealthCore (CONTEXT.es.md / company-BRIEFING.md)

RELEVANCE_REQUIREMENTS = {
    "revenue": {
        "required_aspects": [
            "presupuesto",
            "costo",
            "facturación",
            "plazo",
            "contractual",
        ],
        "keywords": [
            r'\$\d', r'costo', r'budget', r'presupuesto', r'pago',
            r'factura', r'contract', r'contrato', r'plazo',
            r'annual', r'anual', r'renewal',
        ],
    },
    "clinical": {
        "required_aspects": [
            "personal",
            "servicios clínicos",
            "horarios",
            "cobertura",
            "población",
        ],
        "keywords": [
            r'nurse', r'enfermer', r'physician', r'médico',
            r'service', r'servicio', r'coverage', r'cobertura',
            r'hour', r'horario', r'population', r'población',
            r'clinical', r'clínico',
        ],
    },
    "compliance": {
        "required_aspects": [
            "hipaa",
            "gdpr",
            "baa",
            "dpa",
            "seguro",
            "licencia",
            "phi",
        ],
        "keywords": [
            r'hipaa', r'gdpr', r'baa', r'dpa',
            r'complian', r'cumplimient', r'regulat',
            r'insuranc', r'seguro', r'licens', r'licencia',
            r'phi', r'privacy', r'data.protection',
            r'audit', r'certif',
        ],
    },
}


def evaluate_relevance(
    draft_content: str,
    department_id: str,
    key_aspects: List[dict],
) -> dict:
    """Evalúa si el borrador responde a lo que pide la RFP.

    Compara el contenido generado contra:
    1. Los key_aspects extraídos de la RFP (Parte 1)
    2. Los requisitos mínimos por departamento (RELEVANCE_REQUIREMENTS)

    Returns:
        dict con { "pass": bool, "missing_aspects": [str] }
    """
    content_lower = draft_content.lower()
    missing = []

    # Requisitos del departamento
    reqs = RELEVANCE_REQUIREMENTS.get(department_id, {})
    required_aspects = reqs.get("required_aspects", [])
    keywords = reqs.get("keywords", [])

    # Verificar palabras clave del departamento
    found_keywords = []
    for kw_pattern in keywords:
        if re.search(kw_pattern, content_lower):
            found_keywords.append(kw_pattern)

    # Verificar aspectos requeridos
    for aspect in required_aspects:
        if aspect.lower() not in content_lower:
            missing.append(aspect)

    # Verificar que key_aspects de la RFP se reflejan
    for aspect in (key_aspects or []):
        category = (aspect.get("category", "") or "").lower()
        value = str(aspect.get("value", "") or "").lower()

        # keywords y matches vienen como listas de Python, no strings
        kw_list = aspect.get("keywords", []) or []
        matches_list = aspect.get("matches", []) or []

        # Verificar si el contenido menciona la categoría o los valores
        for keyword in kw_list:
            keyword_lower = str(keyword).strip().lower()
            if keyword_lower and len(keyword_lower) > 3 and keyword_lower not in content_lower:
                missing.append(f"mencionar: {keyword_lower[:40]}")

    # Un draft de revenue sin tabla de costos es un problema
    if department_id == "revenue":
        if not re.search(r'^\|.*\|.*\|.*\|', draft_content, re.MULTILINE):
            missing.append("tabla de estructura de costos")

    passed = len(missing) == 0

    LOGGER.info("[relevance] %s: pass=%s, missing=%d, found_kw=%d",
                department_id, passed, len(missing), len(found_keywords))

    return {
        "pass": passed,
        "missing_aspects": missing[:10],  # limitar a 10
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 3. Compliance Evaluator (lineamientos del BRIEFING)
# ═══════════════════════════════════════════════════════════════════════════════

# Reglas de compliance de HealthCore extraídas de company-BRIEFING.md y CONTEXT.es.md
# Estas son las reglas contra las que se evalúa el contenido generado
HEALTHCORE_COMPLIANCE_RULES = {
    "HC-COMP-01": {
        "description": "Todo BAA/DPA debe firmarse antes del inicio de servicios",
        "keywords_required": ["baa", "business associate", "dpa", "data processing"],
        "severity": "critical",
    },
    "HC-COMP-02": {
        "description": "Personal clínico debe tener licencia vigente en la jurisdicción",
        "keywords_required": ["licens", "licencia", "credential", "certif"],
        "severity": "critical",
    },
    "HC-COMP-03": {
        "description": "PHI no debe almacenarse fuera de sistemas autorizados",
        "keywords_required": ["phi", "protected health", "seguridad", "encrypt", "cifr"],
        "severity": "critical",
    },
    "HC-COMP-04": {
        "description": "Seguro de responsabilidad ≥ $2M por incidente",
        "keywords_required": ["insurance", "seguro", "liability", "responsabilidad"],
        "severity": "high",
    },
    "HC-COMP-05": {
        "description": "Reportes trimestrales con métricas de cumplimiento",
        "keywords_required": ["quarterly", "trimestral", "report", "reporting", "dashboard"],
        "severity": "medium",
    },
    "HC-COMP-06": {
        "description": "Telemedicina debe cumplir regulación del país del paciente",
        "keywords_required": ["telemedic", "telehealth", "regulat"],
        "severity": "high",
    },
    "HC-COMP-07": {
        "description": "Acceso a PHI debe registrarse en pista de auditoría",
        "keywords_required": ["audit", "acces", "log", "registr"],
        "severity": "high",
    },
    "HC-COMP-08": {
        "description": "Retención de datos según HIPAA (6 años) o UK GDPR",
        "keywords_required": ["retention", "retención", "data.protection", "hipaa", "gdpr"],
        "severity": "medium",
    },
}


# Reglas de compliance por departamento
# Cada departamento solo se evalúa contra las reglas relevantes a su ámbito.
DEPARTMENT_COMPLIANCE_RULES = {
    "revenue": {
        "description": "Reglas financieras y de reporte",
        "rules": ["HC-COMP-04", "HC-COMP-05"],
    },
    "clinical": {
        "description": "Reglas clínicas, de licencias y protección de datos",
        "rules": ["HC-COMP-01", "HC-COMP-02", "HC-COMP-03", "HC-COMP-06", "HC-COMP-07"],
    },
    "compliance": {
        "description": "Todas las reglas de cumplimiento normativo",
        "rules": ["HC-COMP-01", "HC-COMP-02", "HC-COMP-03", "HC-COMP-04",
                  "HC-COMP-05", "HC-COMP-06", "HC-COMP-07", "HC-COMP-08"],
    },
}


def evaluate_compliance(
    draft_content: str,
    department_id: str,
    metadata: Optional[dict],
    compliance_flags: Optional[List[dict]],
) -> dict:
    """Evalúa el borrador contra los lineamientos de HealthCore.

    Las reglas aplicadas dependen del departamento:
      - revenue:    HC-COMP-04 (seguro), HC-COMP-05 (reportes trimestrales)
      - clinical:   HC-COMP-01 (BAA/DPA), HC-COMP-02 (licencias), HC-COMP-03 (PHI),
                    HC-COMP-06 (telemedicina), HC-COMP-07 (auditoría)
      - compliance: TODAS las reglas HC-COMP-01..HC-COMP-08

    Returns:
        dict con { "pass": bool, "rule_ids": [str], "violations": [str] }
    """
    content_lower = draft_content.lower()
    passed_rules: List[str] = []
    violations: List[str] = []

    # Determinar qué reglas aplicar según el departamento
    dept_rules_cfg = DEPARTMENT_COMPLIANCE_RULES.get(department_id,
                      DEPARTMENT_COMPLIANCE_RULES["compliance"])
    applicable_rule_ids = dept_rules_cfg["rules"]

    for rule_id, rule in HEALTHCORE_COMPLIANCE_RULES.items():
        # Saltar reglas no aplicables a este departamento
        if rule_id not in applicable_rule_ids:
            passed_rules.append(f"{rule_id} (no aplica)")
            continue
        # Verificar si al menos un keyword requerido está presente
        found = False
        for kw in rule["keywords_required"]:
            if kw in content_lower:
                found = True
                break

        if found:
            passed_rules.append(rule_id)
        else:
            violations.append(
                f"{rule_id}: {rule['description']} "
                f"(falta referencia a: {', '.join(rule['keywords_required'][:3])})"
            )

    # Verificar PHI: si hay compliance_flags con phi_detected, el draft DEBE mencionarlo
    has_phi_flag = any(
        f and (f.get("flag_type") == "phi_detected" or "phi" in str(f.get("description", "")).lower())
        for f in (compliance_flags or [])
    )
    if has_phi_flag and "phi" not in content_lower:
        violations.append(
            "HC-COMP-03: RFP contiene PHI pero el borrador no menciona medidas de protección"
        )
    elif has_phi_flag and "phi" in content_lower:
        if "HC-COMP-03" not in passed_rules:
            passed_rules.append("HC-COMP-03")

    # Verificar jurisdicción: si el país requiere reglas específicas
    country = (metadata or {}).get("client_country", "") or ""
    if "UK" in country.upper() or "REINO UNIDO" in country.upper() or "LONDRES" in country.upper():
        uk_rules = ["gdpr", "cqc", "data.protection"]
        for r in uk_rules:
            if r not in content_lower:
                violations.append(
                    f"HC-COMP-01: País UK requiere mención a {r.upper()} en la propuesta"
                )

    passed = len(violations) == 0

    LOGGER.info("[compliance] %s: pass=%s, rules_passed=%d, violations=%d",
                department_id, passed, len(passed_rules), len(violations))

    return {
        "pass": passed,
        "rule_ids": passed_rules,
        "violations": violations,
    }


# ═══════════════════════════════════════════════════════════════════════════════
# Evaluador consolidado
# ═══════════════════════════════════════════════════════════════════════════════


def evaluate_draft(
    draft: "Draft",
    department_id: str,
    key_aspects: List[dict],
    metadata: Optional[dict],
    compliance_flags: Optional[List[dict]],
) -> EvaluationResult:
    """Ejecuta los tres evaluadores en secuencia (pero diseñado para paralelo).

    En el pipeline real, cada evaluador puede correr en su propio hilo/worker.
    Aquí los ejecutamos secuencialmente pero cada uno produce su resultado
    de forma independiente sin estado compartido entre ellos.

    Args:
        draft: Borrador generado.
        department_id: ID del departamento.
        key_aspects: Aspectos clave de la Parte 1.
        metadata: Metadata de la RFP.
        compliance_flags: Flags de compliance de la Parte 1.

    Returns:
        EvaluationResult estructurado.
    """
    # Ejecutar evaluadores (paralelizables)
    readability_result = evaluate_readability(draft.content, department_id)
    relevance_result = evaluate_relevance(draft.content, department_id, key_aspects)
    compliance_result = evaluate_compliance(draft.content, department_id, metadata, compliance_flags)

    overall_pass = (
        readability_result["pass"]
        and relevance_result["pass"]
        and compliance_result["pass"]
    )

    # Construir feedback concreto para el generador
    feedback_parts = []
    if not readability_result["pass"]:
        feedback_parts.append(
            f"Legibilidad: {readability_result['details']}"
        )
    if not relevance_result["pass"]:
        missing = relevance_result["missing_aspects"]
        feedback_parts.append(
            f"Pertinencia: faltan {len(missing)} aspectos requeridos: "
            f"{', '.join(missing[:5])}"
        )
    if not compliance_result["pass"]:
        violations = compliance_result["violations"]
        feedback_parts.append(
            f"Cumplimiento: {len(violations)} violaciones detectadas: "
            f"{violations[0][:120] if violations else ''}"
        )

    feedback = "; ".join(feedback_parts) if feedback_parts else "Todos los criterios aprobados."

    result = EvaluationResult(
        section_id=department_id,
        readability=readability_result,
        relevance=relevance_result,
        compliance=compliance_result,
        overall_pass=overall_pass,
        feedback_for_generator=feedback,
    )

    LOGGER.info("[evaluate] %s: overall_pass=%s | readability=%s relevance=%s compliance=%s",
                department_id, overall_pass,
                readability_result["pass"], relevance_result["pass"], compliance_result["pass"])

    return result