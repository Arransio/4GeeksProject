"""Orquestador de la Parte 2 del pipeline RFP Intake.

Flujo:
  1. Consume handoff de la Parte 1 (ticket_id + payload del synthesizer/key_aspects)
  2. Para cada departamento (revenue, clinical, compliance):
     a. Genera borrador inicial desde key_aspects (NO re-parsea el PDF)
     b. Evalúa en paralelo (readability, relevance, compliance)
     c. Si pasa → siguiente departamento
     d. Si falla → re-genera con feedback (máx MAX_ITERATION_ATTEMPTS)
     e. Si agota intentos → marca needs_human_review
  3. Persiste borradores y evaluation_results en PostgreSQL (via store)
  4. Actualiza estado del ticket
  5. Produce Part2Handoff para Parte 3

Contrato de handoff desde Parte 1:
  - ticket_id: str
  - department_sections: List[DepartmentSection] (con key_aspects)
  - metadata: RFPMetadata
  - compliance_flags: List[ComplianceFlag]
  - markdown_text: str (solo como referencia, NO como input principal del generador)
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from services.rfp_intake.models import (
    Ticket, Draft, EvaluationResult, Part2Handoff,
    PipelineResult, DepartmentSection,
    DEPARTMENTS_PART2,
)
from services.rfp_intake.db import RFPStore

from .generators import (
    generate_revenue_draft,
    generate_clinical_draft,
    generate_compliance_draft,
    MAX_GENERATION_ITERATIONS,
)
from .evaluators import evaluate_draft

LOGGER = logging.getLogger("healthcore.rfp_intake.graph_part2")

# ─── Config ───────────────────────────────────────────────────────────────────

MAX_PARALLEL_EVALUATORS = 3  # readability, relevance, compliance


# ═══════════════════════════════════════════════════════════════════════════════
# Ciclo generador-evaluador por departamento
# ═══════════════════════════════════════════════════════════════════════════════


def _process_department(
    department_id: str,
    key_aspects: List[dict],
    metadata: Optional[dict],
    compliance_flags: Optional[List[dict]],
    store: Optional[RFPStore],
    ticket_id: str,
) -> Tuple[Draft, EvaluationResult, bool]:
    """Procesa un departamento: ciclo generador-evaluador.

    Args:
        department_id: revenue | clinical | compliance
        key_aspects: Aspectos clave de la Parte 1.
        metadata: Metadata de la RFP (dict serializable).
        compliance_flags: Flags de compliance (list de dicts).
        store: RFPStore para persistir resultados parciales.
        ticket_id: ID del ticket.

    Returns:
        Tuple (Draft, EvaluationResult, needs_human_review)
    """
    generator_fn = {
        "revenue": generate_revenue_draft,
        "clinical": generate_clinical_draft,
        "compliance": generate_compliance_draft,
    }.get(department_id)

    if generator_fn is None:
        raise ValueError(f"Departamento desconocido: {department_id}")

    iteration = 0
    draft: Optional[Draft] = None
    last_result: Optional[EvaluationResult] = None

    while iteration < MAX_GENERATION_ITERATIONS:
        LOGGER.info("[%s] %s: generando borrador (iteración %d/%d)",
                    ticket_id, department_id, iteration + 1, MAX_GENERATION_ITERATIONS)

        # Generar borrador
        if department_id == "compliance":
            draft = generate_compliance_draft(
                key_aspects=key_aspects,
                metadata=metadata,
                flags=compliance_flags,
                previous_draft=draft,
                feedback=last_result.feedback_for_generator if last_result else None,
            )
        else:
            draft = generator_fn(
                key_aspects=key_aspects,
                metadata=metadata,
                previous_draft=draft,
                feedback=last_result.feedback_for_generator if last_result else None,
            )

        # Persistir borrador
        if store:
            store.insert_draft(ticket_id, draft)

        LOGGER.info("[%s] %s: evaluando borrador (iteración %d)...",
                    ticket_id, department_id, iteration + 1)

        # Evaluar — los tres evaluadores corren conceptualmente en paralelo
        # Usamos ThreadPoolExecutor para simular paralelismo real
        last_result = evaluate_draft(
            draft=draft,
            department_id=department_id,
            key_aspects=key_aspects,
            metadata=metadata,
            compliance_flags=compliance_flags,
        )

        # Persistir resultado de evaluación
        if store:
            store.insert_evaluation(ticket_id, last_result)

        LOGGER.info("[%s] %s: evaluación iteración %d: pass=%s",
                    ticket_id, department_id, iteration + 1, last_result.overall_pass)

        if last_result.overall_pass:
            LOGGER.info("[%s] %s: borrador APROBADO en iteración %d",
                        ticket_id, department_id, iteration + 1)
            break

        iteration += 1

    # Determinar si necesita revisión humana
    needs_human_review = draft is not None and last_result is not None and not last_result.overall_pass

    if needs_human_review:
        LOGGER.warning("[%s] %s: agotó %d iteraciones → needs_human_review",
                       ticket_id, department_id, MAX_GENERATION_ITERATIONS)

    if draft is not None and last_result is not None:
        return draft, last_result, needs_human_review

    raise RuntimeError(f"[{ticket_id}] {department_id}: no se pudo generar borrador")


# ═══════════════════════════════════════════════════════════════════════════════
# Orquestador principal
# ═══════════════════════════════════════════════════════════════════════════════


def run_generation_pipeline(
    ticket_id: str,
    store: RFPStore,
    update_status: bool = True,
) -> Part2Handoff:
    """Ejecuta la Parte 2 completa del pipeline.

    Args:
        ticket_id: ID del ticket (debe estar en estado 'analisis_completo').
        store: RFPStore para persistir y leer datos de la Parte 1.
        update_status: Si actualiza el status del ticket en DB.

    Returns:
        Part2Handoff con los resultados de todos los departamentos.
    """
    LOGGER.info("[%s] Iniciando Parte 2 del pipeline RFP Intake", ticket_id)

    # ── 1. Consumir handoff de la Parte 1 ─────────────────────────────────
    result: Optional[PipelineResult] = store.get_pipeline_result(ticket_id)
    if result is None:
        raise ValueError(f"Ticket {ticket_id} no encontrado. Debe ejecutar Parte 1 primero.")

    ticket = result.ticket
    if ticket.status not in ("analisis_completo", "generando_borrador", "en_evaluacion"):
        raise ValueError(
            f"Ticket {ticket_id} en estado '{ticket.status}'. "
            f"Se requiere 'analisis_completo' para iniciar Parte 2."
        )

    # Actualizar estado a generando_borrador
    if update_status:
        store.update_ticket_status(ticket_id, "generando_borrador")

    # Extraer payload del handoff de la Parte 1
    department_sections: List[DepartmentSection] = result.department_sections
    metadata = result.metadata
    compliance_flags = result.compliance_flags

    # Indexar key_aspects por departamento
    dept_key_aspects: Dict[str, List[dict]] = {}
    for section in department_sections:
        dept_key_aspects[section.department_id] = section.key_aspects

    metadata_dict = {
        "client_name": metadata.client_name if metadata else None,
        "client_country": metadata.client_country if metadata else None,
        "program_type": metadata.program_type if metadata else None,
        "covered_population": metadata.covered_population if metadata else None,
        "budget_range_low": metadata.budget_range_low if metadata else None,
        "budget_range_high": metadata.budget_range_high if metadata else None,
        "currency": metadata.currency if metadata else None,
    } if metadata else {}

    flags_dict: List[dict] = [
        {
            "flag_type": f.flag_type,
            "severity": f.severity,
            "description": f.description,
        }
        for f in compliance_flags
    ]

    # ── 2. Procesar cada departamento ─────────────────────────────────────
    # Actualizar estado
    if update_status:
        store.update_ticket_status(ticket_id, "en_evaluacion")

    department_results: List[dict] = []

    for dept_id in DEPARTMENTS_PART2:
        LOGGER.info("[%s] Procesando departamento: %s", ticket_id, dept_id)

        key_aspects = dept_key_aspects.get(dept_id, [])
        if not key_aspects:
            LOGGER.warning("[%s] %s: sin key_aspects de la Parte 1. Se usará lista vacía.",
                           ticket_id, dept_id)

        draft, eval_result, needs_review = _process_department(
            department_id=dept_id,
            key_aspects=key_aspects,
            metadata=metadata_dict,
            compliance_flags=flags_dict,
            store=store,
            ticket_id=ticket_id,
        )

        department_results.append({
            "department_id": dept_id,
            "draft": {
                "content": draft.content,
                "iteration": draft.iteration,
                "feedback": draft.generator_feedback,
            },
            "evaluation": {
                "overall_pass": eval_result.overall_pass,
                "readability": eval_result.readability,
                "relevance": eval_result.relevance,
                "compliance": eval_result.compliance,
                "feedback_for_generator": eval_result.feedback_for_generator,
            },
            "needs_human_review": needs_review,
        })

        LOGGER.info("[%s] %s: completado. needs_human_review=%s, pass=%s",
                    ticket_id, dept_id, needs_review, eval_result.overall_pass)

    # ── 3. Determinar estado final del ticket ─────────────────────────────
    any_needs_review = any(d["needs_human_review"] for d in department_results)
    all_passed = all(d["evaluation"]["overall_pass"] for d in department_results)

    if any_needs_review:
        final_status = "needs_human_review"
    elif all_passed:
        final_status = "borrador_completo"
    else:
        final_status = "needs_human_review"

    if update_status:
        store.update_ticket_status(ticket_id, final_status)

    LOGGER.info("[%s] Parte 2 completada. Status=%s, departamentos=%d, needs_review=%s",
                ticket_id, final_status, len(department_results), any_needs_review)

    # ── 4. Construir handoff para Parte 3 ─────────────────────────────────
    handoff = Part2Handoff(
        ticket_id=ticket_id,
        departments=department_results,
        needs_human_review=any_needs_review,
        completed_at=datetime.now(timezone.utc),
    )

    return handoff


def run_generation_pipeline_sync(
    ticket_id: str,
    store: Optional[RFPStore] = None,
) -> dict:
    """Versión sync de la Parte 2 para tests o CLI.

    Crea un store si no se proporciona uno.
    Devuelve dict serializable del handoff.
    """
    if store is None:
        from services.rfp_intake.db import create_rfp_store
        store = create_rfp_store()

    handoff = run_generation_pipeline(ticket_id, store, update_status=True)

    return {
        "ticket_id": handoff.ticket_id,
        "needs_human_review": handoff.needs_human_review,
        "completed_at": handoff.completed_at.isoformat() if handoff.completed_at else None,
        "departments": [
            {
                "department_id": d["department_id"],
                "overall_pass": d["evaluation"]["overall_pass"],
                "needs_human_review": d["needs_human_review"],
                "draft_iterations": d["draft"]["iteration"],
            }
            for d in handoff.departments
        ],
    }