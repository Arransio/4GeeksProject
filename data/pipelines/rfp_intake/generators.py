"""Generadores de borradores departamentales (Parte 2 del Hito 9).

Cada departamento tiene su propio agente generador que recibe el resumen
(key_aspects) producido por la Parte 1 — NO re-ingiere el PDF crudo.

Departamentos:
  - revenue:    Revenue Cycle — propuesta económica detallada
  - clinical:   Clinical Operations — propuesta clínica y staffing
  - compliance: Compliance & Regulatory — cumplimiento normativo

Cada generador produce un borrador en markdown con la estructura
de sección económica esperada según los lineamientos de HealthCore
(definidos en company-BRIEFING.md y CONTEXT.es.md).
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from services.rfp_intake.models import (
    Draft, DepartmentSection, EvaluationResult,
)

LOGGER = logging.getLogger("healthcore.rfp_intake.generators")

# ─── Límite máximo de iteraciones del ciclo generador-evaluador ───────────────

MAX_GENERATION_ITERATIONS = 3


def generate_revenue_draft(
    key_aspects: List[dict],
    metadata: Optional[dict],
    previous_draft: Optional[Draft] = None,
    feedback: Optional[str] = None,
) -> Draft:
    """Genera borrador de propuesta económica para Revenue Cycle.

    Input: key_aspects del worker de revenue (Parte 1) + metadata.
    NO recibe el PDF crudo.

    Args:
        key_aspects: Aspectos clave detectados por revenue worker.
        metadata: Metadatos de la RFP (presupuesto, plazo, etc.).
        previous_draft: Borrador previo si es una re-generación.
        feedback: Feedback del evaluador si es una re-generación.

    Returns:
        Draft con el contenido generado.
    """
    LOGGER.info("Generating revenue draft (iteration=%d, feedback=%s)",
                (previous_draft.iteration + 1) if previous_draft else 0,
                bool(feedback))

    # ── Extraer datos de key_aspects ──────────────────────────────────────
    budget_info = ""
    contract_term = ""
    for aspect in (key_aspects or []):
        cat = aspect.get("category", "")
        if cat == "rango_presupuesto":
            matches = aspect.get("matches", [])
            if matches:
                budget_info = "; ".join(matches)
        elif cat == "plazo_contrato":
            contract_term = aspect.get("value", "")
        elif cat == "keywords_detectados":
            pass  # metadata general

    client_name = (metadata or {}).get("client_name", "Cliente")
    budget_low = (metadata or {}).get("budget_range_low")
    budget_high = (metadata or {}).get("budget_range_high")
    currency = (metadata or {}).get("currency", "USD")

    if budget_low and budget_high:
        budget_str = f"{currency} {budget_low:,.0f} - {budget_high:,.0f}"
    elif budget_info:
        budget_str = budget_info
    else:
        budget_str = "A negociar"

    # ── Construir borrador ────────────────────────────────────────────────
    lines = [
        f"# Propuesta Económica — {client_name}",
        "",
        f"## Resumen Financiero",
        "",
        f"**Presupuesto estimado:** {budget_str}",
        f"**Plazo contractual:** {contract_term or 'Por definir'}",
        "",
        "## Estructura de Costos Propuesta",
        "",
        "| Concepto | Costo Mensual Estimado | Costo Anual Estimado | Notas |",
        "|---|---|---|---|",
    ]

    # Costos base según el perfil
    if budget_low and budget_high:
        annual_mid = (budget_low + budget_high) / 2
        monthly_mid = annual_mid / 12
        lines.append(
            f"| Servicios in-situ (personal clínico) | "
            f"{currency} {monthly_mid * 0.6:,.0f} | "
            f"{currency} {annual_mid * 0.6:,.0f} | Personal dedicado |"
        )
        lines.append(
            f"| Telemedicina 24/7 | "
            f"{currency} {monthly_mid * 0.15:,.0f} | "
            f"{currency} {annual_mid * 0.15:,.0f} | Cobertura continua |"
        )
        lines.append(
            f"| Programas preventivos y vacunación | "
            f"{currency} {monthly_mid * 0.15:,.0f} | "
            f"{currency} {annual_mid * 0.15:,.0f} | Incluye materiales |"
        )
        lines.append(
            f"| Administración y reporting | "
            f"{currency} {monthly_mid * 0.10:,.0f} | "
            f"{currency} {annual_mid * 0.10:,.0f} | Dashboard trimestral |"
        )
        lines.append(
            f"| **Total estimado** | "
            f"**{currency} {monthly_mid:,.0f}** | "
            f"**{currency} {annual_mid:,.0f}** | |"
        )
    else:
        lines.append("| Servicios in-situ (personal clínico) | Por cotizar | Por cotizar | Depende del alcance |")
        lines.append("| Telemedicina 24/7 | Por cotizar | Por cotizar | Cobertura continua |")
        lines.append("| Programas preventivos | Por cotizar | Por cotizar | Incluye materiales |")
        lines.append("| Administración y reporting | Por cotizar | Por cotizar | Dashboard trimestral |")
        lines.append("| **Total estimado** | **Por cotizar** | **Por cotizar** | |")

    lines.extend([
        "",
        "## Términos Contractuales",
        "",
        f"- **Duración del contrato:** {contract_term or '12 meses con opción a renovación'}",
        "- **Facturación:** Mensual vencida, con detalle de servicios prestados",
        "- **Ajuste anual:** Según IPC del país de facturación",
        "- **Cobertura de seguro:** Responsabilidad civil profesional incluida",
        "- **BAA/DPA:** Se firma Business Associate Agreement (US) o Data Processing Agreement (UK)",
        "",
        "## Próximos Pasos",
        "",
        "1. Revisión interna del equipo de Revenue Cycle",
        "2. Confirmación de disponibilidad de personal clínico",
        "3. Preparación de contrato y BAA/DPA",
        "4. Programación de kick-off",
    ])

    iteration = (previous_draft.iteration + 1) if previous_draft else 0

    return Draft(
        department_id="revenue",
        content="\n".join(lines),
        iteration=iteration,
        section_format="markdown",
        generator_feedback=feedback,
    )


def generate_clinical_draft(
    key_aspects: List[dict],
    metadata: Optional[dict],
    previous_draft: Optional[Draft] = None,
    feedback: Optional[str] = None,
) -> Draft:
    """Genera borrador de propuesta clínica para Clinical Operations.

    Input: key_aspects del worker de clinical (Parte 1).
    NO recibe el PDF crudo.
    """
    LOGGER.info("Generating clinical draft (iteration=%d, feedback=%s)",
                (previous_draft.iteration + 1) if previous_draft else 0,
                bool(feedback))

    # Extraer datos
    services = []
    staffing = []
    population = ""
    for aspect in (key_aspects or []):
        cat = aspect.get("category", "")
        if cat == "servicios_solicitados":
            services = aspect.get("keywords", [])
        elif cat == "requisitos_staff":
            staffing = aspect.get("matches", [])
        elif cat == "poblacion_cubierta":
            population = aspect.get("value", "")

    client_name = (metadata or {}).get("client_name", "Cliente")
    country = (metadata or {}).get("client_country", "")

    lines = [
        f"# Propuesta Clínica — {client_name}",
        "",
        "## Personal Clínico Propuesto",
        "",
        "| Rol | Dedicación | Licencia Requerida |",
        "|---|---|---|",
    ]

    if any("nurse" in str(s).lower() for s in services + staffing):
        lines.append("| Enfermero/a de Práctica Avanzada (APRN) | 3 días/semana | Estado correspondiente |")
    else:
        lines.append("| Coordinador/a de Salud Ocupacional | Tiempo completo | Experiencia en salud laboral |")

    if any("physician" in str(s).lower() for s in services) or any("physician" in str(s).lower() for s in staffing):
        lines.append("| Médico Director (supervisión) | 4 horas/semana | Licencia estatal activa |")
    else:
        lines.append("| Médico Supervisor | 2 horas/semana | Licencia estatal activa |")

    lines.extend([
        "| Personal de apoyo administrativo | Tiempo completo | — |",
        "",
        "## Servicios Clínicos Incluidos",
        "",
    ])

    if services:
        for s in services:
            lines.append(f"- **{s.replace('_', ' ').title()}**")
    else:
        lines.extend([
            "- Atención primaria in-situ",
            "- Evaluaciones de salud anuales",
            "- Manejo de enfermedades crónicas",
            "- Vacunación (estacional y ocupacional)",
            "- Evaluaciones ergonómicas",
        ])

    if population:
        lines.extend([
            "",
            f"## Población Cubierta",
            "",
            f"Aproximadamente **{population}** empleados/beneficiarios.",
        ])

    country_note = ""
    if "UK" in country.upper() or "REINO UNIDO" in country.upper() or "LONDRES" in country.upper():
        country_note = "Proveedor registrado en CQC. Cumplimiento con UK GDPR."
    elif "US" in country.upper() or "ESTADOS UNIDOS" in country.upper() or "TX" in country.upper():
        country_note = "Personal licenciado en el estado correspondiente. Cumplimiento HIPAA."

    if country_note:
        lines.extend([
            "",
            f"## Nota por Jurisdicción",
            "",
            country_note,
        ])

    lines.extend([
        "",
        "## Horarios y Cobertura",
        "",
        "- **Atención in-situ:** Lunes a viernes, horario laboral estándar",
        "- **Telemedicina:** 24/7 para urgencias ocupacionales",
        "- **Tiempo de respuesta:** < 2 horas para consultas no urgentes",
    ])

    if "US" in country.upper() or "ESTADOS UNIDOS" in country.upper() or not country:
        lines.extend([
            "",
            "## Protección de Datos y Cumplimiento",
            "",
            "- **BAA:** Se firmará Business Associate Agreement antes del inicio de servicios (HC-COMP-01)",
            "- **PHI:** Toda la información protegida de salud se manejará exclusivamente en sistemas autorizados y cifrados (HC-COMP-03)",
            "- **Auditoría:** El acceso a PHI se registrará en pista de auditoría con timestamp, usuario y acción realizada (HC-COMP-07)",
            "- **Telemedicina:** Las consultas por telemedicina cumplen la regulación aplicable según la jurisdicción del paciente (HC-COMP-06)",
        ])
    elif "UK" in country.upper() or "REINO UNIDO" in country.upper():
        lines.extend([
            "",
            "## Protección de Datos y Cumplimiento",
            "",
            "- **DPA:** Se firmará Data Processing Agreement antes del inicio de servicios (HC-COMP-01)",
            "- **PHI:** Toda la información protegida se manejará exclusivamente en sistemas autorizados (HC-COMP-03)",
            "- **Auditoría:** El acceso a PHI se registrará en pista de auditoría (HC-COMP-07)",
            "- **Telemedicina:** Las consultas por telemedicina cumplen UK GDPR (HC-COMP-06)",
        ])

    iteration = (previous_draft.iteration + 1) if previous_draft else 0

    return Draft(
        department_id="clinical",
        content="\n".join(lines),
        iteration=iteration,
        section_format="markdown",
        generator_feedback=feedback,
    )


def generate_compliance_draft(
    key_aspects: List[dict],
    metadata: Optional[dict],
    flags: Optional[List[dict]],
    previous_draft: Optional[Draft] = None,
    feedback: Optional[str] = None,
) -> Draft:
    """Genera borrador de propuesta de cumplimiento para Compliance.

    Input: key_aspects del worker de compliance (Parte 1) + compliance flags.
    NO recibe el PDF crudo.
    """
    LOGGER.info("Generating compliance draft (iteration=%d, feedback=%s)",
                (previous_draft.iteration + 1) if previous_draft else 0,
                bool(feedback))

    regulatory = []
    jurisdiction = ""
    phi_detected = False

    for aspect in (key_aspects or []):
        cat = aspect.get("category", "")
        if cat == "requisitos_regulatorios":
            regulatory = aspect.get("keywords", [])
        elif cat == "jurisdiccion":
            jurisdiction = aspect.get("value", "")
        elif cat == "regulacion":
            jurisdiction = aspect.get("value", "")

    for flag in (flags or []):
        if flag.get("flag_type") == "phi_detected" or flag.get("severity") == "critical":
            phi_detected = True

    client_name = (metadata or {}).get("client_name", "Cliente")
    country = (metadata or {}).get("client_country", "")

    # Determinar marco regulatorio
    us_rules = "HIPAA, OSHA, ADA, state-specific licensing"
    uk_rules = "UK GDPR, CQC registration, Data Protection Act 2018"

    # Reglas de compliance de HealthCore (desde company-BRIEFING.md y CONTEXT.es.md)
    # Estas son las reglas contra las que evaluarán los evaluadores
    compliance_rules = [
        "HC-COMP-01: Todo BAA/DPA debe firmarse antes del inicio de servicios",
        "HC-COMP-02: Personal clínico debe tener licencia vigente en la jurisdicción",
        "HC-COMP-03: Datos de pacientes (PHI) no deben almacenarse fuera de sistemas autorizados",
        "HC-COMP-04: El proveedor debe mantener seguro de responsabilidad ≥ $2M por incidente",
        "HC-COMP-05: Reportes trimestrales deben incluir métricas de cumplimiento",
        "HC-COMP-06: Telemedicina debe cumplir regulaciones del país de origen del paciente",
        "HC-COMP-07: Todo acceso a PHI debe registrarse en pista de auditoría",
        "HC-COMP-08: El plazo de retención de datos cumple con HIPAA (6 años) o UK GDPR (según corresponda)",
    ]

    lines = [
        f"# Propuesta de Cumplimiento Normativo — {client_name}",
        "",
        "## Marcos Regulatorios Aplicables",
        "",
        f"**País:** {country or 'Por determinar'}",
    ]

    if "UK" in str(country).upper() or "REINO UNIDO" in str(country).upper() or "CQC" in str(jurisdiction).upper():
        lines.append(f"**Regulación:** {uk_rules}")
    else:
        lines.append(f"**Regulación:** {us_rules}")

    if phi_detected:
        lines.extend([
            "",
            "> ⚠️ **ALERTA:** Este RFP contiene PHI (Protected Health Information).",
            "> Se requiere manejo especial y revisión inmediata de Compliance.",
            "> El proveedor debe garantizar almacenamiento y transmisión seguros.",
        ])

    lines.extend([
        "",
        "## Reglas de Cumplimiento Aplicables",
        "",
        "| ID | Regla | Estado |",
        "|---|---|---|",
    ])

    for rule in compliance_rules:
        lines.append(f"| {rule.split(':')[0]} | {rule.split(':', 1)[1].strip()} | Pendiente de verificación |")

    lines.extend([
        "",
        "## Acuerdos y Documentación Requerida",
        "",
        "- **BAA (Business Associate Agreement):** Requerido para operaciones en EE.UU.",
        "- **DPA (Data Processing Agreement):** Requerido para operaciones en Reino Unido",
        "- **Certificado de seguro:** Mínimo $2M por incidente",
        "- **Licencias del personal:** Verificación antes del inicio",
        "- **Plan de respuesta a violaciones de datos:** Obligatorio bajo HIPAA/GDPR",
        "",
        "## Salvaguardas Técnicas y Organizativas",
        "",
        "- Cifrado en reposo (AES-256) y en tránsito (TLS 1.3)",
        "- Autenticación multifactor (MFA) para todo acceso a PHI",
        "- Auditoría de acceso trimestral",
        "- Plan de continuidad de negocio y recuperación ante desastres (BCP/DRP)",
    ])

    if phi_detected:
        lines.extend([
            "",
            "## ⚠️ Medidas Adicionales por PHI Detectada",
            "",
            "- Revisión inmediata por el equipo de Compliance",
            "- Notificación al DPO (Data Protection Officer)",
            "- Evaluación de Impacto de Protección de Datos (DPIA) requerida",
            "- Almacenamiento en entorno aislado hasta autorización",
        ])

    iteration = (previous_draft.iteration + 1) if previous_draft else 0

    return Draft(
        department_id="compliance",
        content="\n".join(lines),
        iteration=iteration,
        section_format="markdown",
        generator_feedback=feedback,
    )