"""Orquestador de la Parte 3 del pipeline RFP Intake.

Flujo:
  1. Consume el Part2Handoff (borradores aprobados o needs_human_review)
  2. Para cada departamento:
     a. Crea ApprovalRequest con el aprobador designado (desde BRIEFING)
     b. PERSISTE estado vía checkpointer (SQLite/Postgres)
     c. INTERRUMPE — espera respuesta humana (aprobado/rechazado/changes)
     d. Si rechazado → puede re-generar (máx iteraciones)
     e. Si aprobado → pasa al siguiente departamento
  3. Detecta conflictos entre departamentos (triggers del BRIEFING)
     a. Si hay conflicto → arbitraje fijo (Dra. Sandra Okonkwo)
     b. NO usa LLM para arbitrar — es determinista
  4. Cuando TODOS los departamentos aprueban → genera documento final
  5. Estado del ticket: esperando_aprobacion → terminado

Aprobadores por departamento (desde CONTEXT.es.md / company-BRIEFING):
  - revenue:    Tom Callahan
  - clinical:   Dr. Marcus Reid
  - compliance: Claire Whitfield

Árbitro fijo: Dra. Sandra Okonkwo (CEO)

Triggers de conflicto:
  - budget_vs_staffing        (Revenue vs Clinical)
  - compliance_vs_operations  (Compliance vs Clinical)
  - budget_vs_compliance      (Revenue vs Compliance)

thread_id namespacing: rfp-{ticket_id}
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from services.rfp_intake.models import (
    Ticket, Part2Handoff, Part3State, ApprovalRequest,
    TrazabilidadEntry, ConflictRecord, FinalDocument,
    DEPARTMENTS_PART2, APPROVERS, ARBITER_NAME, CONFLICT_TRIGGERS,
)
from services.rfp_intake.db import RFPStore

LOGGER = logging.getLogger("healthcore.rfp_intake.graph_part3")

# ─── Config ───────────────────────────────────────────────────────────────────

MAX_APPROVAL_ITERATIONS = 3  # Máximo de veces que un depto puede rechazar/re-pedir cambios
THREAD_PREFIX = "rfp"  # Namespace para thread_id del checkpointer


# ═══════════════════════════════════════════════════════════════════════════════
# Helpers de trazabilidad
# ═══════════════════════════════════════════════════════════════════════════════

def _trazar(store: RFPStore, ticket_id: str, node_id: str, agent: str,
           input_summary: str, output_summary: str) -> None:
    """Registra un evento de trazabilidad."""
    entry = TrazabilidadEntry(
        node_id=node_id,
        agent=agent,
        input_summary=input_summary,
        output_summary=output_summary,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )
    store.insert_trazabilidad(ticket_id, entry)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ═══════════════════════════════════════════════════════════════════════════════
# Estado del pipeline (checkpointer)
# ═══════════════════════════════════════════════════════════════════════════════

def _save_state(store: RFPStore, state: Part3State) -> None:
    """Persiste el estado actual del pipeline."""
    state.updated_at = _now_iso()
    store.save_part3_state(state.ticket_id, state)


def _load_or_create_state(store: RFPStore, ticket_id: str,
                          departments: List[str]) -> Part3State:
    """Carga estado existente o crea uno nuevo."""
    existing = store.get_part3_state(ticket_id)
    if existing and existing.current_stage != "pendiente":
        LOGGER.info("[%s] Estado Part3 recuperado: stage=%s", ticket_id, existing.current_stage)
        return existing

    state = Part3State(
        ticket_id=ticket_id,
        departments=departments,
        department_status={d: "pending" for d in departments},
        current_stage="pendiente",
        created_at=_now_iso(),
        updated_at=_now_iso(),
    )
    _save_state(store, state)
    return state


# ═══════════════════════════════════════════════════════════════════════════════
# Creación de solicitudes de aprobación
# ═══════════════════════════════════════════════════════════════════════════════

def _create_approval_request(
    store: RFPStore,
    ticket_id: str,
    department_id: str,
    draft_content: str,
    iteration: int,
) -> ApprovalRequest:
    """Crea una solicitud de aprobación para un departamento.

    Esta solicitud queda en estado 'pending' hasta que el humano
    la apruebe, rechace o solicite cambios (vía API).
    """
    approver = APPROVERS.get(department_id, ARBITER_NAME)
    request = ApprovalRequest(
        department_id=department_id,
        draft_content=draft_content,
        iteration=iteration,
        approver_name=approver,
        status="pending",
    )
    store.insert_approval_request(ticket_id, request)

    _trazar(
        store, ticket_id,
        node_id=f"approval_request.{department_id}",
        agent="pipeline_part3",
        input_summary=f"Solicitar aprobación de {department_id} a {approver} (iteración {iteration})",
        output_summary=f"ApprovalRequest creado para {department_id}, estado=pending",
    )

    return request


# ═══════════════════════════════════════════════════════════════════════════════
# Detección y resolución de conflictos (árbitro fijo)
# ═══════════════════════════════════════════════════════════════════════════════

# Mapa de conflictos → departamentos involucrados
CONFLICT_DEPARTMENT_MAP = {
    "budget_vs_staffing": ["revenue", "clinical"],
    "compliance_vs_operations": ["compliance", "clinical"],
    "budget_vs_compliance": ["revenue", "compliance"],
}

# Reglas de resolución deterministas (NO LLM)
# El árbitro fijo (Dra. Sandra Okonkwo) tiene reglas predefinidas:
ARBITER_RULES = {
    "budget_vs_staffing": (
        "Se prioriza la calidad asistencial. Si el presupuesto es insuficiente "
        "para cubrir el staffing clínico requerido, se ajusta el presupuesto "
        "antes que reducir personal. Aprobado por Dra. Sandra Okonkwo."
    ),
    "compliance_vs_operations": (
        "El cumplimiento normativo no se negocia. Los requisitos de HIPAA/UK GDPR "
        "y las obligaciones regulatorias prevalecen sobre consideraciones operativas. "
        "Cualquier cambio operativo debe cumplir con compliance. Aprobado por Dra. Sandra Okonkwo."
    ),
    "budget_vs_compliance": (
        "Las inversiones en cumplimiento son obligatorias y no discrecionales. "
        "Si el presupuesto no cubre los requisitos de compliance, debe aumentarse "
        "el presupuesto. Aprobado por Dra. Sandra Okonkwo."
    ),
}


def _detect_conflicts(department_results: List[dict]) -> List[ConflictRecord]:
    """Detecta conflictos entre departamentos usando reglas deterministas.

    Args:
        department_results: Lista de dicts con resultados por depto (de Part2Handoff).

    Returns:
        Lista de ConflictRecord detectados.
    """
    conflicts: List[ConflictRecord] = []

    # Indexar drafts por departamento para facilitar búsqueda
    drafts_by_dept: Dict[str, str] = {}
    for dept_result in department_results:
        dept_id = dept_result.get("department_id", "")
        draft = dept_result.get("draft", {})
        drafts_by_dept[dept_id] = draft.get("content", "")

    # Verificar cada trigger de conflicto
    # budget_vs_staffing: Revenue habla de presupuesto ajustado y Clinical pide más staff
    if "revenue" in drafts_by_dept and "clinical" in drafts_by_dept:
        revenue_content = drafts_by_dept["revenue"].lower()
        clinical_content = drafts_by_dept["clinical"].lower()
        budget_mentions = ["presupuesto ajustado", "recorte", "reducción", "budget reduction",
                          "cost saving", "sin margen", "no hay presupuesto"]
        staff_mentions = ["más personal", "additional staff", "contratar", "staff increase",
                         "necesitamos más", "insuficiente personal", "staff shortage"]

        has_budget_stress = any(t in revenue_content for t in budget_mentions)
        has_staff_needs = any(t in clinical_content for t in staff_mentions)

        if has_budget_stress and has_staff_needs:
            conflicts.append(ConflictRecord(
                conflict_type="budget_vs_staffing",
                departments=["revenue", "clinical"],
                description="Revenue propone reducción de presupuesto mientras Clinical "
                           "solicita más personal. Conflicto entre restricción financiera "
                           "y necesidades de staffing.",
                resolved_by=ARBITER_NAME,
                resolution=ARBITER_RULES["budget_vs_staffing"],
                resolved_at=_now_iso(),
            ))

    # compliance_vs_operations: Compliance impone restricciones que Clinical no contempla
    if "compliance" in drafts_by_dept and "clinical" in drafts_by_dept:
        compliance_content = drafts_by_dept["compliance"].lower()
        clinical_content = drafts_by_dept["clinical"].lower()
        compliance_restrictions = ["restricción", "prohibido", "requisito obligatorio",
                                   "mandatory", "no permitido", "debe cumplir"]
        clinical_ops = ["acceso rápido", "rapid access", "sin demora", "immediate",
                        "proceso ágil", "flexibilidad operativa"]

        has_restrictions = any(t in compliance_content for t in compliance_restrictions)
        has_agile_ops = any(t in clinical_content for t in clinical_ops)

        if has_restrictions and has_agile_ops:
            conflicts.append(ConflictRecord(
                conflict_type="compliance_vs_operations",
                departments=["compliance", "clinical"],
                description="Compliance impone restricciones regulatorias que pueden "
                           "entrar en conflicto con la agilidad operativa que Clinical necesita.",
                resolved_by=ARBITER_NAME,
                resolution=ARBITER_RULES["compliance_vs_operations"],
                resolved_at=_now_iso(),
            ))

    # budget_vs_compliance: Revenue limita gastos que Compliance requiere
    if "revenue" in drafts_by_dept and "compliance" in drafts_by_dept:
        revenue_content = drafts_by_dept["revenue"].lower()
        compliance_content = drafts_by_dept["compliance"].lower()
        budget_focus = ["presupuesto ajustado", "cost saving", "reducción de costos",
                       "sin presupuesto", "no asignado", "budget limit"]
        compliance_costs = ["inversión en cumplimiento", "costo de implementación",
                           "recursos necesarios", "required investment", "auditoría",
                           "herramientas de compliance", "compliance tools"]

        has_budget_limit = any(t in revenue_content for t in budget_focus)
        has_compliance_cost = any(t in compliance_content for t in compliance_costs)

        if has_budget_limit and has_compliance_cost:
            conflicts.append(ConflictRecord(
                conflict_type="budget_vs_compliance",
                departments=["revenue", "compliance"],
                description="Revenue busca reducir costos mientras Compliance requiere "
                           "inversiones obligatorias en cumplimiento normativo.",
                resolved_by=ARBITER_NAME,
                resolution=ARBITER_RULES["budget_vs_compliance"],
                resolved_at=_now_iso(),
            ))

    return conflicts


def _resolve_conflicts(store: RFPStore, ticket_id: str,
                       conflicts: List[ConflictRecord],
                       state: Part3State) -> None:
    """Persiste los conflictos detectados y actualiza el estado.

    El árbitro es FIJO y DETERMINISTA (Dra. Sandra Okonkwo).
    NO se usa LLM para arbitrar.
    """
    for conflict in conflicts:
        store.insert_conflict(ticket_id, conflict)
        state.conflicts.append({
            "conflict_type": conflict.conflict_type,
            "departments": conflict.departments,
            "description": conflict.description,
            "resolved_by": conflict.resolved_by,
            "resolution": conflict.resolution,
            "resolved_at": conflict.resolved_at,
        })

        _trazar(
            store, ticket_id,
            node_id=f"arbitrate.{conflict.conflict_type}",
            agent=ARBITER_NAME,
            input_summary=f"Conflicto {conflict.conflict_type} entre {','.join(conflict.departments)}",
            output_summary=f"Resuelto por {ARBITER_NAME}: {conflict.resolution[:100]}...",
        )

        LOGGER.info("[%s] Conflicto '%s' resuelto por %s: %s",
                    ticket_id, conflict.conflict_type, conflict.resolved_by,
                    conflict.resolution[:80])

    if conflicts:
        state.current_stage = "arbitraje"
        _save_state(store, state)


# ═══════════════════════════════════════════════════════════════════════════════
# Generación del documento final
# ═══════════════════════════════════════════════════════════════════════════════

def _build_final_document(
    store: RFPStore,
    ticket_id: str,
    department_drafts: Dict[str, Dict],
    state: Part3State,
) -> FinalDocument:
    """Ensambla el documento final consolidado.

    Combina todos los borradores aprobados en un solo documento markdown,
    incluyendo portada, índice, secciones departamentales y resoluciones
    de conflictos.
    """
    now = _now_iso()

    # Obtener metadata del ticket
    pipeline_result = store.get_pipeline_result(ticket_id)
    client_name = ""
    if pipeline_result and pipeline_result.metadata:
        client_name = pipeline_result.metadata.client_name or ""

    # Construir approver list
    approved_by: List[dict] = []
    for dept_id, info in department_drafts.items():
        approver_name = APPROVERS.get(dept_id, ARBITER_NAME)
        approved_by.append({
            "department": dept_id,
            "approver": approver_name,
            "approved_at": now,
        })

    # Secciones del documento final
    sections: List[str] = []
    sections.append(f"# Propuesta HealthCore — {client_name or ticket_id}")
    sections.append("")
    sections.append(f"**Generado:** {now}")
    sections.append(f"**Ticket:** {ticket_id}")
    sections.append("")
    sections.append("---")
    sections.append("")
    sections.append("## Índice")
    sections.append("")
    for i, dept_id in enumerate(DEPARTMENTS_PART2, 1):
        dept_name = {"revenue": "Revenue Cycle", "clinical": "Clinical Operations",
                     "compliance": "Compliance & Regulatory"}.get(dept_id, dept_id)
        sections.append(f"{i}. [{dept_name}](#{dept_id})")
    if state.conflicts:
        sections.append(f"{len(DEPARTMENTS_PART2) + 1}. [Resoluciones de Conflictos](#conflictos)")
    sections.append("")
    sections.append("---")
    sections.append("")

    # Secciones departamentales
    for dept_id in DEPARTMENTS_PART2:
        dept_name = {"revenue": "Revenue Cycle", "clinical": "Clinical Operations",
                     "compliance": "Compliance & Regulatory"}.get(dept_id, dept_id)
        approver_name = APPROVERS.get(dept_id, ARBITER_NAME)
        info = department_drafts.get(dept_id, {})
        content = info.get("content", "*Sin contenido*")
        iteration = info.get("iteration", 0)
        sections.append(f"<a name='{dept_id}'></a>")
        sections.append(f"## {i}. {dept_name}")
        sections.append("")
        sections.append(f"**Aprobado por:** {approver_name}")
        sections.append(f"**Iteración:** {iteration + 1}")
        sections.append(f"**Estado:** Aprobado ✓")
        sections.append("")
        sections.append(content)
        sections.append("")
        sections.append("---")
        sections.append("")

    # Sección de conflictos (si los hay)
    if state.conflicts:
        sections.append("<a name='conflictos'></a>")
        sections.append(f"## {len(DEPARTMENTS_PART2) + 1}. Resoluciones de Conflictos")
        sections.append("")
        for conflict in state.conflicts:
            sections.append(f"### Conflicto: {conflict.get('conflict_type', '')}")
            sections.append(f"**Departamentos involucrados:** {', '.join(conflict.get('departments', []))}")
            sections.append(f"**Descripción:** {conflict.get('description', '')}")
            sections.append(f"**Árbitro:** {conflict.get('resolved_by', ARBITER_NAME)}")
            sections.append(f"**Resolución:** {conflict.get('resolution', '')}")
            sections.append("")

    final_content = "\n".join(sections)

    document = FinalDocument(
        ticket_id=ticket_id,
        content=final_content,
        approved_by=approved_by,
        conflicts_resolved=state.conflicts,
        generated_at=now,
    )

    store.save_final_document(ticket_id, document)

    _trazar(
        store, ticket_id,
        node_id="final_document.generate",
        agent="pipeline_part3",
        input_summary=f"Generar documento final con {len(approved_by)} aprobaciones",
        output_summary=f"Documento final generado ({len(final_content)} chars)",
    )

    LOGGER.info("[%s] Documento final generado (%d chars, %d aprobaciones)",
                ticket_id, len(final_content), len(approved_by))

    return document


# ═══════════════════════════════════════════════════════════════════════════════
# Orquestador principal
# ═══════════════════════════════════════════════════════════════════════════════

def run_approval_pipeline(
    ticket_id: str,
    store: RFPStore,
    update_status: bool = True,
    department_drafts_override: Optional[Dict[str, Dict]] = None,
) -> Part3State:
    """Ejecuta la Parte 3 del pipeline — Aprobación humana con HITL.

    Args:
        ticket_id: ID del ticket (debe estar en estado 'borrador_completo' o 'needs_human_review').
        store: RFPStore para persistir y leer datos.
        update_status: Si actualiza el status del ticket en DB.
        department_drafts_override: Para tests — override de drafts por departamento.

    Returns:
        Part3State con el estado final del pipeline.
    """
    LOGGER.info("[%s] Iniciando Parte 3 del pipeline RFP Intake", ticket_id)

    # ── 1. Cargar handoff de la Parte 2 ──────────────────────────────────
    ticket = store.get_ticket(ticket_id)
    if ticket is None:
        raise ValueError(f"Ticket {ticket_id} no encontrado. Debe ejecutar Parte 1 y 2 primero.")

    # Verificar estado válido
    valid_statuses = ("borrador_completo", "needs_human_review", "esperando_aprobacion",
                      "analisis_completo")
    if ticket.status not in valid_statuses:
        raise ValueError(
            f"Ticket {ticket_id} en estado '{ticket.status}'. "
            f"Se requiere uno de: {', '.join(valid_statuses)} para iniciar Parte 3."
        )

    # Cargar drafts de la Parte 2
    drafts = store.get_drafts(ticket_id)
    evaluations = store.get_evaluations(ticket_id)

    if not drafts and not department_drafts_override:
        raise ValueError(
            f"Ticket {ticket_id} no tiene borradores. Debe ejecutar Parte 2 primero."
        )

    # Indexar drafts por departamento (última iteración de cada uno)
    department_drafts: Dict[str, Dict] = {}
    if department_drafts_override:
        department_drafts = department_drafts_override
    else:
        for d in drafts:
            dept_id = d.department_id
            # Solo la última iteración
            if dept_id not in department_drafts or d.iteration > department_drafts[dept_id].get("iteration", -1):
                department_drafts[dept_id] = {
                    "content": d.content,
                    "iteration": d.iteration,
                }

    # ── 2. Crear o recuperar estado ───────────────────────────────────────
    state = _load_or_create_state(store, ticket_id, list(department_drafts.keys()))

    # Si ya está terminado, devolver estado
    if state.current_stage == "terminado":
        LOGGER.info("[%s] Parte 3 ya completada. Estado: terminado", ticket_id)
        return state

    # ── 3. Actualizar estado del ticket ──────────────────────────────────
    if update_status and state.current_stage != "esperando_aprobacion":
        store.update_ticket_status(ticket_id, "esperando_aprobacion")
        state.current_stage = "esperando_aprobacion"
        state.esperando_aprobacion_desde = _now_iso()
        _save_state(store, state)

    # ── 4. Procesar cada departamento — crear solicitudes de aprobación ──
    for dept_id in DEPARTMENTS_PART2:
        if dept_id not in department_drafts:
            LOGGER.warning("[%s] %s: sin borrador disponible, se omite", ticket_id, dept_id)
            continue

        # Verificar si ya fue aprobado
        dept_status = state.department_status.get(dept_id, "pending")
        if dept_status == "approved":
            LOGGER.info("[%s] %s: ya aprobado anteriormente, se omite", ticket_id, dept_id)
            continue

        draft_info = department_drafts[dept_id]
        draft_content = draft_info.get("content", "")
        iteration = draft_info.get("iteration", 0)

        # Obtener iteración desde el estado si venimos de un resume
        current_iteration = state.iteration_count

        # ── 4a. Crear solicitud de aprobación (checkpoint persistente) ──
        approval = _create_approval_request(
            store=store,
            ticket_id=ticket_id,
            department_id=dept_id,
            draft_content=draft_content,
            iteration=current_iteration,
        )

        # ── 4b. Persistir estado ANTES del interrupt ──────────────────────
        state.department_status[dept_id] = "awaiting_approval"
        state.current_stage = "esperando_aprobacion"
        state.iteration_count = current_iteration
        _save_state(store, state)

        LOGGER.info("[%s] %s: esperando aprobación de %s (request creada, estado=pending)",
                    ticket_id, dept_id, approval.approver_name)

    # ── 5. Verificar solicitudes pendientes ──────────────────────────────
    pending_requests = store.get_approval_requests(ticket_id)
    pending_count = sum(1 for r in pending_requests if r.status == "pending")

    LOGGER.info("[%s] Parte 3: %d solicitudes pendientes de aprobación humana",
                ticket_id, pending_count)

    # Si no hay solicitudes pendientes, avanzar
    if pending_count == 0:
        # Verificar que todas están aprobadas
        all_approved = all(
            state.department_status.get(d, "pending") == "approved"
            for d in DEPARTMENTS_PART2 if d in department_drafts
        )

        if all_approved:
            # ── 6. Detectar y resolver conflictos ──────────────────────────
            department_results_list = [
                {
                    "department_id": dept_id,
                    "draft": department_drafts.get(dept_id, {}),
                }
                for dept_id in DEPARTMENTS_PART2 if dept_id in department_drafts
            ]
            conflicts = _detect_conflicts(department_results_list)
            if conflicts:
                _resolve_conflicts(store, ticket_id, conflicts, state)

            # ── 7. Generar documento final ────────────────────────────────
            _build_final_document(store, ticket_id, department_drafts, state)

            state.current_stage = "terminado"
            _save_state(store, state)

            if update_status:
                store.update_ticket_status(ticket_id, "terminado")

            LOGGER.info("[%s] Parte 3 COMPLETADA. Documento final generado.", ticket_id)
        else:
            LOGGER.info("[%s] Parte 3: aún hay departamentos no aprobados.", ticket_id)

    return state


# ═══════════════════════════════════════════════════════════════════════════════
# API de aprobación (llamada por el endpoint REST)
# ═══════════════════════════════════════════════════════════════════════════════

def process_approval_response(
    ticket_id: str,
    department_id: str,
    status: str,
    response_note: Optional[str] = None,
    store: Optional[RFPStore] = None,
) -> Part3State:
    """Procesa la respuesta de un aprobador humano.

    Args:
        ticket_id: ID del ticket.
        department_id: Departamento a aprobar.
        status: 'approved' | 'rejected' | 'changes_requested'
        response_note: Nota del aprobador.
        store: RFPStore.

    Returns:
        Part3State actualizado.
    """
    if store is None:
        from .db import create_rfp_store
        store = create_rfp_store()

    if status not in ("approved", "rejected", "changes_requested"):
        raise ValueError(f"Status inválido: '{status}'. Use 'approved', 'rejected' o 'changes_requested'.")

    # Actualizar la solicitud de aprobación
    store.update_approval_status(ticket_id, department_id, status, response_note)

    # Cargar estado
    state = store.get_part3_state(ticket_id)
    if state is None:
        raise ValueError(f"No hay estado Part3 para ticket {ticket_id}. Ejecute el pipeline primero.")

    # Registrar trazabilidad
    _trazar(
        store, ticket_id,
        node_id=f"approval_response.{department_id}",
        agent=APPROVERS.get(department_id, ARBITER_NAME),
        input_summary=f"Respuesta de aprobación para {department_id}: {status}",
        output_summary=f"Estado: {status}. Nota: {response_note or '(sin nota)'}",
    )

    if status == "approved":
        state.department_status[department_id] = "approved"
    elif status in ("rejected", "changes_requested"):
        state.department_status[department_id] = status

    _save_state(store, state)

    LOGGER.info("[%s] %s → %s. Nota: %s", ticket_id, department_id, status, response_note)

    return state


# ═══════════════════════════════════════════════════════════════════════════════
# Resume / continuar pipeline
# ═══════════════════════════════════════════════════════════════════════════════

def resume_approval_pipeline(
    ticket_id: str,
    store: Optional[RFPStore] = None,
    update_status: bool = True,
) -> Part3State:
    """Reanuda el pipeline de aprobación desde el último checkpoint.

    Verifica qué departamentos están aprobados y cuáles aún esperan,
    y Continúa desde donde se quedó.

    Args:
        ticket_id: ID del ticket.
        store: RFPStore.
        update_status: Si actualiza el status del ticket en DB.

    Returns:
        Part3State actualizado.
    """
    if store is None:
        from .db import create_rfp_store
        store = create_rfp_store()

    state = store.get_part3_state(ticket_id)
    if state is None:
        raise ValueError(f"No hay estado Part3 para ticket {ticket_id}. Use run_approval_pipeline primero.")

    LOGGER.info("[%s] Reanudando Parte 3 desde stage=%s", ticket_id, state.current_stage)

    # Cargar drafts
    drafts = store.get_drafts(ticket_id)
    department_drafts: Dict[str, Dict] = {}
    for d in drafts:
        dept_id = d.department_id
        if dept_id not in department_drafts or d.iteration > department_drafts[dept_id].get("iteration", -1):
            department_drafts[dept_id] = {
                "content": d.content,
                "iteration": d.iteration,
            }

    # Revisar solicitudes pendientes
    pending_requests = store.get_approval_requests(ticket_id)
    has_pending = any(r.status == "pending" for r in pending_requests)

    if has_pending:
        LOGGER.info("[%s] Hay solicitudes pendientes. Esperando respuesta humana.", ticket_id)
        state.current_stage = "esperando_aprobacion"
        _save_state(store, state)
        return state

    # Todas revisadas — verificar aprobaciones
    all_approved = all(
        state.department_status.get(d, "pending") == "approved"
        for d in DEPARTMENTS_PART2 if d in department_drafts
    )

    if all_approved:
        # Detectar conflictos
        department_results_list = [
            {"department_id": dept_id, "draft": department_drafts.get(dept_id, {})}
            for dept_id in DEPARTMENTS_PART2 if dept_id in department_drafts
        ]
        conflicts = _detect_conflicts(department_results_list)
        if conflicts:
            _resolve_conflicts(store, ticket_id, conflicts, state)

        # Generar documento final
        _build_final_document(store, ticket_id, department_drafts, state)

        state.current_stage = "terminado"
        _save_state(store, state)

        if update_status:
            store.update_ticket_status(ticket_id, "terminado")

        LOGGER.info("[%s] Resume: Parte 3 COMPLETADA. Documento final generado.", ticket_id)
    else:
        LOGGER.info("[%s] Resume: aún hay departamentos no aprobados.", ticket_id)

    return state


def run_approval_pipeline_sync(
    ticket_id: str,
    store: Optional[RFPStore] = None,
) -> dict:
    """Versión sync de la Parte 3 para tests o CLI.

    Crea un store si no se proporciona uno.
    Devuelve dict serializable del estado.
    """
    if store is None:
        from services.rfp_intake.db import create_rfp_store
        store = create_rfp_store()

    state = run_approval_pipeline(ticket_id, store, update_status=True)

    return {
        "ticket_id": state.ticket_id,
        "current_stage": state.current_stage,
        "department_status": state.department_status,
        "iteration_count": state.iteration_count,
        "conflicts": state.conflicts,
        "timestamp": _now_iso(),
    }