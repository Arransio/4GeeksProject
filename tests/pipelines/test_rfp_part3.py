"""Tests de integración para la Parte 3 del pipeline RFP Intake.

Cubre:
  - Creación de solicitudes de aprobación (ApprovalRequest) en SQLite
  - Flujo interrupt/resume: aprobar B mientras A está pendiente
  - Flujo completo con todos los departamentos aprobados → documento final
  - Detección de conflictos determinista entre departamentos
  - Árbitro fijo (Dra. Sandra Okonkwo) NO usa LLM
  - Trazabilidad registrada en cada paso
  - Estados del ticket: esperando_aprobacion → terminado
  - Iteraciones y re-intentos
"""

import json
import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from services.rfp_intake.db import SQLiteRFPStore
from services.rfp_intake.models import (
    Ticket, Part3State, ApprovalRequest, TrazabilidadEntry,
    ConflictRecord, FinalDocument, DEPARTMENTS_PART2, APPROVERS, ARBITER_NAME,
)
from data.pipelines.rfp_intake.graph_part3 import (
    run_approval_pipeline,
    run_approval_pipeline_sync,
    process_approval_response,
    resume_approval_pipeline,
    _create_approval_request,
    _detect_conflicts,
    _resolve_conflicts,
    _build_final_document,
    _load_or_create_state,
    _trazar,
    CONFLICT_TRIGGERS,
    ARBITER_RULES,
)


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _make_ticket(store: SQLiteRFPStore, ticket_id: str, status: str = "analisis_completo",
                 rfp_id: str = None):
    """Crea un ticket de prueba en la base de datos."""
    rfp_id = rfp_id or f"RFP-{ticket_id}"
    store._connection.execute(
        """INSERT INTO rfp_tickets (ticket_id, rfp_id, status, raw_pdf_path)
           VALUES (?, ?, ?, '/tmp/test.pdf')""",
        (ticket_id, rfp_id, status),
    )
    store._connection.commit()


def _add_draft(store: SQLiteRFPStore, ticket_id: str, department_id: str,
               content: str, iteration: int = 0):
    """Inserta un draft de prueba en la base de datos."""
    store._connection.execute(
        """INSERT INTO rfp_drafts (ticket_id, department_id, content, iteration, section_format)
           VALUES (?, ?, ?, ?, 'markdown')""",
        (ticket_id, department_id, content, iteration),
    )
    store._connection.commit()


# ═══════════════════════════════════════════════════════════════════════════════
# Tests de la Parte 3 — Persistencia directa en SQLite
# ═══════════════════════════════════════════════════════════════════════════════

class TestPart3Persistence(unittest.TestCase):
    """Tests de las operaciones CRUD de Parte 3 en SQLiteRFPStore."""

    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(self.db_fd)
        self.store = SQLiteRFPStore(self.db_path)
        self.ticket_id = "test-p3-persist-001"
        _make_ticket(self.store, self.ticket_id)

    def tearDown(self):
        self.store.close()
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    # ── Approval Requests ────────────────────────────────────────────────

    def test_insert_and_get_approval_request(self):
        """Insertar y recuperar una solicitud de aprobación."""
        req = ApprovalRequest(
            department_id="revenue",
            draft_content="Propuesta económica para Revenue Cycle",
            iteration=0,
            approver_name="Tom Callahan",
            status="pending",
        )
        self.store.insert_approval_request(self.ticket_id, req)

        requests = self.store.get_approval_requests(self.ticket_id)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].department_id, "revenue")
        self.assertEqual(requests[0].approver_name, "Tom Callahan")
        self.assertEqual(requests[0].status, "pending")

    def test_update_approval_status(self):
        """Actualizar el status de una solicitud de aprobación."""
        req = ApprovalRequest(
            department_id="clinical",
            draft_content="Propuesta clínica",
            iteration=0,
            approver_name="Dr. Marcus Reid",
            status="pending",
        )
        self.store.insert_approval_request(self.ticket_id, req)

        self.store.update_approval_status(self.ticket_id, "clinical", "approved")

        requests = self.store.get_approval_requests(self.ticket_id)
        self.assertEqual(requests[0].status, "approved")
        self.assertIsNotNone(requests[0].reviewed_at)

    def test_multiple_approval_requests(self):
        """Múltiples solicitudes de aprobación por departamento."""
        for dept in DEPARTMENTS_PART2:
            req = ApprovalRequest(
                department_id=dept,
                draft_content=f"Propuesta para {dept}",
                iteration=0,
                approver_name=APPROVERS.get(dept, ARBITER_NAME),
                status="pending",
            )
            self.store.insert_approval_request(self.ticket_id, req)

        requests = self.store.get_approval_requests(self.ticket_id)
        self.assertEqual(len(requests), 3)
        depts = [r.department_id for r in requests]
        self.assertIn("revenue", depts)
        self.assertIn("clinical", depts)
        self.assertIn("compliance", depts)

    def test_approval_request_with_response_note(self):
        """Solicitud con nota de respuesta."""
        req = ApprovalRequest(
            department_id="compliance",
            draft_content="Propuesta de compliance",
            iteration=0,
            approver_name="Claire Whitfield",
            status="pending",
        )
        self.store.insert_approval_request(self.ticket_id, req)
        self.store.update_approval_status(
            self.ticket_id, "compliance", "changes_requested",
            response_note="Falta la sección BAA",
        )

        requests = self.store.get_approval_requests(self.ticket_id)
        self.assertEqual(requests[0].status, "changes_requested")
        self.assertEqual(requests[0].response_note, "Falta la sección BAA")

    # ── Part3 State (checkpointer) ──────────────────────────────────────

    def test_save_and_load_part3_state(self):
        """Guardar y recuperar el estado del pipeline."""
        state = Part3State(
            ticket_id=self.ticket_id,
            departments=["revenue", "clinical", "compliance"],
            department_status={"revenue": "pending", "clinical": "awaiting_approval", "compliance": "pending"},
            current_stage="esperando_aprobacion",
            iteration_count=1,
        )
        self.store.save_part3_state(self.ticket_id, state)

        loaded = self.store.get_part3_state(self.ticket_id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.ticket_id, self.ticket_id)
        self.assertEqual(loaded.current_stage, "esperando_aprobacion")
        self.assertEqual(loaded.iteration_count, 1)
        self.assertEqual(loaded.department_status["clinical"], "awaiting_approval")

    def test_update_part3_state(self):
        """Actualizar un estado existente."""
        state = Part3State(
            ticket_id=self.ticket_id,
            departments=["revenue"],
            department_status={"revenue": "pending"},
            current_stage="pendiente",
        )
        self.store.save_part3_state(self.ticket_id, state)

        state.current_stage = "terminado"
        state.department_status["revenue"] = "approved"
        self.store.save_part3_state(self.ticket_id, state)

        loaded = self.store.get_part3_state(self.ticket_id)
        self.assertEqual(loaded.current_stage, "terminado")
        self.assertEqual(loaded.department_status["revenue"], "approved")

    def test_get_nonexistent_state_returns_none(self):
        """Estado inexistente debe devolver None."""
        state = self.store.get_part3_state("nonexistent")
        self.assertIsNone(state)

    # ── Trazabilidad ────────────────────────────────────────────────────

    def test_insert_and_get_trazabilidad(self):
        """Insertar y recuperar trazabilidad."""
        entry = TrazabilidadEntry(
            node_id="approval_request.revenue",
            agent="pipeline_part3",
            input_summary="Solicitar aprobación de revenue",
            output_summary="ApprovalRequest creado, estado=pending",
            timestamp="2024-01-01T00:00:00Z",
        )
        self.store.insert_trazabilidad(self.ticket_id, entry)

        entries = self.store.get_trazabilidad(self.ticket_id)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].node_id, "approval_request.revenue")
        self.assertEqual(entries[0].agent, "pipeline_part3")

    def test_multiple_trazabilidad_entries(self):
        """Múltiples entries de trazabilidad preservan orden."""
        entries_data = [
            ("node.1", "agent_a", "input1", "output1"),
            ("node.2", "agent_b", "input2", "output2"),
            ("node.3", "agent_c", "input3", "output3"),
        ]
        for node_id, agent, inp, out in entries_data:
            self.store.insert_trazabilidad(self.ticket_id, TrazabilidadEntry(
                node_id=node_id, agent=agent,
                input_summary=inp, output_summary=out,
                timestamp=f"2024-01-01T00:0{entries_data.index((node_id,agent,inp,out))+1}:00Z",
            ))

        entries = self.store.get_trazabilidad(self.ticket_id)
        self.assertEqual(len(entries), 3)

    # ── Conflict Records ────────────────────────────────────────────────

    def test_insert_and_get_conflict(self):
        """Insertar y recuperar un registro de conflicto."""
        conflict = ConflictRecord(
            conflict_type="budget_vs_staffing",
            departments=["revenue", "clinical"],
            description="Revenue propone recorte vs Clinical pide más personal",
            resolved_by=ARBITER_NAME,
            resolution=ARBITER_RULES["budget_vs_staffing"],
            resolved_at="2024-01-01T00:00:00Z",
        )
        self.store.insert_conflict(self.ticket_id, conflict)

        conflicts = self.store.get_conflicts(self.ticket_id)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].conflict_type, "budget_vs_staffing")
        self.assertEqual(conflicts[0].resolved_by, ARBITER_NAME)
        self.assertIn("calidad asistencial", conflicts[0].resolution)

    def test_multiple_conflicts(self):
        """Múltiples conflictos para un mismo ticket."""
        for ctype in CONFLICT_TRIGGERS:
            conflict = ConflictRecord(
                conflict_type=ctype,
                departments=ctype.split("_vs_"),
                description=f"Conflicto de {ctype}",
                resolved_by=ARBITER_NAME,
                resolution=ARBITER_RULES.get(ctype, "Resolución por defecto"),
                resolved_at="2024-01-01T00:00:00Z",
            )
            self.store.insert_conflict(self.ticket_id, conflict)

        conflicts = self.store.get_conflicts(self.ticket_id)
        self.assertEqual(len(conflicts), 3)
        self.assertEqual(conflicts[0].conflict_type, "budget_vs_staffing")
        self.assertEqual(conflicts[1].conflict_type, "compliance_vs_operations")
        self.assertEqual(conflicts[2].conflict_type, "budget_vs_compliance")

    # ── Final Document ──────────────────────────────────────────────────

    def test_save_and_get_final_document(self):
        """Guardar y recuperar el documento final."""
        doc = FinalDocument(
            ticket_id=self.ticket_id,
            content="# Documento Final\n\nContenido de prueba",
            approved_by=[
                {"department": "revenue", "approver": "Tom Callahan", "approved_at": "2024-01-01T00:00:00Z"},
            ],
            conflicts_resolved=[],
            generated_at="2024-01-01T00:00:00Z",
        )
        self.store.save_final_document(self.ticket_id, doc)

        loaded = self.store.get_final_document(self.ticket_id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.ticket_id, self.ticket_id)
        self.assertIn("Documento Final", loaded.content)
        self.assertEqual(len(loaded.approved_by), 1)

    def test_get_nonexistent_document_returns_none(self):
        """Documento inexistente debe devolver None."""
        doc = self.store.get_final_document("nonexistent")
        self.assertIsNone(doc)

    def test_update_final_document(self):
        """Actualizar un documento existente."""
        doc = FinalDocument(
            ticket_id=self.ticket_id,
            content="Versión 1",
            approved_by=[],
            conflicts_resolved=[],
        )
        self.store.save_final_document(self.ticket_id, doc)

        doc.content = "Versión 2"
        doc.approved_by = [{"department": "revenue", "approver": "Tom Callahan"}]
        self.store.save_final_document(self.ticket_id, doc)

        loaded = self.store.get_final_document(self.ticket_id)
        self.assertEqual(loaded.content, "Versión 2")
        self.assertEqual(len(loaded.approved_by), 1)


# ═══════════════════════════════════════════════════════════════════════════════
# Tests del orquestador graph_part3
# ═══════════════════════════════════════════════════════════════════════════════

class TestPart3GraphHelpers(unittest.TestCase):
    """Tests de funciones helper de graph_part3."""

    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(self.db_fd)
        self.store = SQLiteRFPStore(self.db_path)
        self.ticket_id = "test-p3-graph-001"
        _make_ticket(self.store, self.ticket_id)

    def tearDown(self):
        self.store.close()
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    # ── _trazar ─────────────────────────────────────────────────────────

    def test_trazar_creates_entry(self):
        """_trazar debe crear una entrada de trazabilidad."""
        _trazar(
            self.store, self.ticket_id,
            node_id="test.node",
            agent="test_agent",
            input_summary="input de prueba",
            output_summary="output de prueba",
        )
        entries = self.store.get_trazabilidad(self.ticket_id)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].node_id, "test.node")
        self.assertEqual(entries[0].agent, "test_agent")

    # ── _load_or_create_state ──────────────────────────────────────────

    def test_load_or_create_new_state(self):
        """Debe crear un nuevo estado si no existe."""
        state = _load_or_create_state(
            self.store, self.ticket_id,
            ["revenue", "clinical", "compliance"],
        )
        self.assertEqual(state.ticket_id, self.ticket_id)
        self.assertEqual(state.current_stage, "pendiente")
        self.assertEqual(len(state.departments), 3)
        self.assertEqual(state.department_status["revenue"], "pending")

    def test_load_or_create_existing_state(self):
        """Debe cargar estado existente."""
        # Crear estado primero
        state = _load_or_create_state(
            self.store, self.ticket_id,
            ["revenue", "clinical", "compliance"],
        )
        state.current_stage = "esperando_aprobacion"
        self.store.save_part3_state(self.ticket_id, state)

        # Cargar de nuevo
        loaded = _load_or_create_state(
            self.store, self.ticket_id,
            ["revenue", "clinical", "compliance"],
        )
        self.assertEqual(loaded.current_stage, "esperando_aprobacion")

    # ── _create_approval_request ───────────────────────────────────────

    def test_create_approval_request_with_approver(self):
        """_create_approval_request debe crear con el aprobador correcto."""
        req = _create_approval_request(
            self.store, self.ticket_id,
            department_id="revenue",
            draft_content="Propuesta Revenue Cycle",
            iteration=0,
        )
        self.assertEqual(req.department_id, "revenue")
        self.assertEqual(req.approver_name, "Tom Callahan")
        self.assertEqual(req.status, "pending")

        # Verificar persistencia
        requests = self.store.get_approval_requests(self.ticket_id)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].approver_name, "Tom Callahan")

    def test_create_approval_request_all_departments(self):
        """Crear solicitudes para todos los departamentos."""
        for dept in DEPARTMENTS_PART2:
            _create_approval_request(
                self.store, self.ticket_id,
                department_id=dept,
                draft_content=f"Propuesta {dept}",
                iteration=0,
            )

        requests = self.store.get_approval_requests(self.ticket_id)
        self.assertEqual(len(requests), 3)

        approvers = {r.department_id: r.approver_name for r in requests}
        self.assertEqual(approvers["revenue"], "Tom Callahan")
        self.assertEqual(approvers["clinical"], "Dr. Marcus Reid")
        self.assertEqual(approvers["compliance"], "Claire Whitfield")

    # ── _detect_conflicts ─────────────────────────────────────────────

    def test_detect_budget_vs_staffing_conflict(self):
        """Detectar conflicto budget_vs_staffing cuando Revenue menciona recorte y Clinical pide staff."""
        dept_results = [
            {"department_id": "revenue", "draft": {"content": "Proponemos un presupuesto ajustado con cost saving significativos"}},
            {"department_id": "clinical", "draft": {"content": "Necesitamos más personal para cubrir el staff increase requerido"}},
            {"department_id": "compliance", "draft": {"content": "Cumplimos con todos los requisitos HIPAA"}},
        ]
        conflicts = _detect_conflicts(dept_results)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].conflict_type, "budget_vs_staffing")
        self.assertEqual(conflicts[0].departments, ["revenue", "clinical"])

    def test_detect_compliance_vs_operations_conflict(self):
        """Detectar conflicto compliance_vs_operations."""
        dept_results = [
            {"department_id": "revenue", "draft": {"content": "Presupuesto estándar"}},
            {"department_id": "clinical", "draft": {"content": "Necesitamos acceso rápido sin demora a los datos"}},
            {"department_id": "compliance", "draft": {"content": "Es requisito obligatorio y no permitido el acceso sin restricción"}},
        ]
        conflicts = _detect_conflicts(dept_results)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].conflict_type, "compliance_vs_operations")

    def test_detect_budget_vs_compliance_conflict(self):
        """Detectar conflicto budget_vs_compliance."""
        dept_results = [
            {"department_id": "revenue", "draft": {"content": "Estamos en cost saving, sin presupuesto para nuevos gastos"}},
            {"department_id": "clinical", "draft": {"content": "Staff clínico adecuado"}},
            {"department_id": "compliance", "draft": {"content": "Se requiere inversión en cumplimiento y recursos necesarios para auditoría"}},
        ]
        conflicts = _detect_conflicts(dept_results)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].conflict_type, "budget_vs_compliance")

    def test_no_conflict_when_no_triggers(self):
        """No debe detectar conflictos cuando no hay triggers."""
        dept_results = [
            {"department_id": "revenue", "draft": {"content": "Presupuesto dentro de lo normal, todo en orden"}},
            {"department_id": "clinical", "draft": {"content": "Personal suficiente, operaciones normales"}},
            {"department_id": "compliance", "draft": {"content": "Todo en cumplimiento"}},
        ]
        conflicts = _detect_conflicts(dept_results)
        self.assertEqual(len(conflicts), 0)

    def test_multiple_conflicts_detected(self):
        """Detectar múltiples conflictos simultáneos."""
        dept_results = [
            {"department_id": "revenue", "draft": {"content": "Presupuesto ajustado con cost saving. Sin presupuesto para compliance."}},
            {"department_id": "clinical", "draft": {"content": "Necesitamos más personal y acceso rápido sin demora"}},
            {"department_id": "compliance", "draft": {"content": "Restricción: es requisito obligatorio. Inversión en cumplimiento necesaria."}},
        ]
        conflicts = _detect_conflicts(dept_results)
        # Debería detectar los 3 conflictos
        conflict_types = [c.conflict_type for c in conflicts]
        self.assertIn("budget_vs_staffing", conflict_types)
        self.assertIn("compliance_vs_operations", conflict_types)
        self.assertIn("budget_vs_compliance", conflict_types)

    # ── _resolve_conflicts ────────────────────────────────────────────

    def test_resolve_conflicts_persists_and_logs(self):
        """Resolver conflictos debe persistir y registrar trazabilidad."""
        state = _load_or_create_state(
            self.store, self.ticket_id,
            ["revenue", "clinical", "compliance"],
        )
        conflicts = [
            ConflictRecord(
                conflict_type="budget_vs_staffing",
                departments=["revenue", "clinical"],
                description="Test",
                resolved_by=ARBITER_NAME,
                resolution=ARBITER_RULES["budget_vs_staffing"],
                resolved_at="2024-01-01T00:00:00Z",
            )
        ]
        _resolve_conflicts(self.store, self.ticket_id, conflicts, state)

        # Verificar persistencia
        stored = self.store.get_conflicts(self.ticket_id)
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0].conflict_type, "budget_vs_staffing")

        # Verificar trazabilidad
        entries = self.store.get_trazabilidad(self.ticket_id)
        self.assertGreaterEqual(len(entries), 1)
        self.assertIn("arbitrate", entries[0].node_id)

    # ── _build_final_document ─────────────────────────────────────────

    def test_build_final_document_without_conflicts(self):
        """Construir documento final sin conflictos."""
        state = _load_or_create_state(
            self.store, self.ticket_id,
            ["revenue", "clinical", "compliance"],
        )
        state.department_status = {d: "approved" for d in DEPARTMENTS_PART2}

        department_drafts = {
            "revenue": {"content": "Propuesta Revenue", "iteration": 0},
            "clinical": {"content": "Propuesta Clinical", "iteration": 0},
            "compliance": {"content": "Propuesta Compliance", "iteration": 2},
        }

        doc = _build_final_document(
            self.store, self.ticket_id, department_drafts, state,
        )
        self.assertIsNotNone(doc)
        self.assertIn("Propuesta HealthCore", doc.content)
        self.assertIn("Revenue Cycle", doc.content)
        self.assertIn("Clinical Operations", doc.content)
        self.assertIn("Compliance & Regulatory", doc.content)
        self.assertIn("Propuesta Revenue", doc.content)
        self.assertIn("Propuesta Clinical", doc.content)
        self.assertIn("Propuesta Compliance", doc.content)

        # Verificar que incluye aprobadores
        self.assertEqual(len(doc.approved_by), 3)

    def test_build_final_document_with_conflicts(self):
        """Construir documento final con conflictos."""
        state = _load_or_create_state(
            self.store, self.ticket_id,
            ["revenue", "clinical", "compliance"],
        )
        state.department_status = {d: "approved" for d in DEPARTMENTS_PART2}
        state.conflicts = [
            {
                "conflict_type": "budget_vs_staffing",
                "departments": ["revenue", "clinical"],
                "description": "Conflicto de prueba",
                "resolved_by": ARBITER_NAME,
                "resolution": ARBITER_RULES["budget_vs_staffing"],
            }
        ]

        department_drafts = {
            "revenue": {"content": "Propuesta Revenue", "iteration": 0},
            "clinical": {"content": "Propuesta Clinical", "iteration": 0},
            "compliance": {"content": "Propuesta Compliance", "iteration": 0},
        }

        doc = _build_final_document(
            self.store, self.ticket_id, department_drafts, state,
        )
        self.assertIsNotNone(doc)
        self.assertIn("Resoluciones de Conflictos", doc.content)
        self.assertIn("budget_vs_staffing", doc.content)


# ═══════════════════════════════════════════════════════════════════════════════
# Tests de integración del pipeline completo
# ═══════════════════════════════════════════════════════════════════════════════

class TestPart3PipelineIntegration(unittest.TestCase):
    """Tests de integración del pipeline completo de Parte 3."""

    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(self.db_fd)
        self.store = SQLiteRFPStore(self.db_path)
        self.ticket_id = "test-p3-int-001"

        # Crear ticket en estado borrador_completo
        _make_ticket(self.store, self.ticket_id, status="borrador_completo")

        # Crear drafts para los 3 departamentos
        for dept in DEPARTMENTS_PART2:
            _add_draft(self.store, self.ticket_id, dept,
                       f"Propuesta de {dept} - versión final aprobada internamente",
                       iteration=2)

    def tearDown(self):
        self.store.close()
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    # ── Pipeline interrupt/resume ──────────────────────────────────────

    def test_approval_pipeline_creates_requests(self):
        """run_approval_pipeline debe crear solicitudes para cada departamento."""
        state = run_approval_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
        )

        # Verificar estado del ticket
        ticket = self.store.get_ticket(self.ticket_id)
        self.assertEqual(ticket.status, "esperando_aprobacion")

        # Verificar solicitudes creadas
        requests = self.store.get_approval_requests(self.ticket_id)
        self.assertGreaterEqual(len(requests), 3)

        depts = {r.department_id for r in requests}
        for d in ("revenue", "clinical", "compliance"):
            self.assertIn(d, depts)

    def test_approve_one_department_keeps_pipeline_waiting(self):
        """Aprobar un departamento mientras otros están pendientes."""
        state = run_approval_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
        )

        # Aprobar revenue
        state = process_approval_response(
            self.ticket_id, "revenue", "approved",
            response_note="Aprobado",
            store=self.store,
        )

        # Revenue debe estar approved, otros pendientes
        self.assertEqual(state.department_status["revenue"], "approved")
        self.assertIn(state.department_status.get("clinical"), ("pending", "awaiting_approval"))

        # Ticket debe seguir en esperando_aprobacion
        ticket = self.store.get_ticket(self.ticket_id)
        self.assertEqual(ticket.status, "esperando_aprobacion")

    def test_approve_all_departments_completes_pipeline(self):
        """Aprobar todos los departamentos debe completar el pipeline y generar documento final."""
        state = run_approval_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
        )

        # Aprobar todos
        for dept in DEPARTMENTS_PART2:
            state = process_approval_response(
                self.ticket_id, dept, "approved",
                response_note=f"{dept} aprobado",
                store=self.store,
            )

        # Reanudar pipeline
        state = resume_approval_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
        )

        # Debe estar terminado
        self.assertEqual(state.current_stage, "terminado")
        ticket = self.store.get_ticket(self.ticket_id)
        self.assertEqual(ticket.status, "terminado")

        # Verificar documento final
        doc = self.store.get_final_document(self.ticket_id)
        self.assertIsNotNone(doc)
        self.assertIn("Propuesta de revenue", doc.content)

    def test_reject_one_department(self):
        """Rechazar un departamento debe registrar el rechazo."""
        state = run_approval_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
        )

        state = process_approval_response(
            self.ticket_id, "compliance", "rejected",
            response_note="Falta documentación BAA requerida",
            store=self.store,
        )

        self.assertEqual(state.department_status["compliance"], "rejected")

        # Verificar persistencia
        requests = self.store.get_approval_requests(self.ticket_id)
        compliance_req = [r for r in requests if r.department_id == "compliance"]
        self.assertEqual(len(compliance_req), 1)
        self.assertEqual(compliance_req[0].status, "rejected")
        self.assertEqual(compliance_req[0].response_note, "Falta documentación BAA requerida")

    def test_changes_requested(self):
        """Solicitar cambios debe registrar el status changes_requested."""
        state = run_approval_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
        )

        state = process_approval_response(
            self.ticket_id, "clinical", "changes_requested",
            response_note="Agregar más detalles sobre staffing de enfermería",
            store=self.store,
        )

        self.assertEqual(state.department_status["clinical"], "changes_requested")

    def test_interrupt_resume_flow(self):
        """Flujo completo: crear → aprobar B y C mientras A pendiente → reanudar."""
        state = run_approval_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
        )

        # Aprobar B (clinical)
        state = process_approval_response(
            self.ticket_id, "clinical", "approved", store=self.store,
        )
        self.assertEqual(state.department_status["clinical"], "approved")

        # Aprobar C (compliance)
        state = process_approval_response(
            self.ticket_id, "compliance", "approved", store=self.store,
        )
        self.assertEqual(state.department_status["compliance"], "approved")

        # A debe seguir pendiente
        self.assertEqual(state.department_status["revenue"], "awaiting_approval")

        # Reanudar debe indicar que aún hay pendientes
        state = resume_approval_pipeline(
            ticket_id=self.ticket_id, store=self.store,
        )
        self.assertEqual(state.current_stage, "esperando_aprobacion")

        # Ahora aprobar A
        state = process_approval_response(
            self.ticket_id, "revenue", "approved", store=self.store,
        )
        self.assertEqual(state.department_status["revenue"], "approved")

        # Reanudar debe completar
        state = resume_approval_pipeline(
            ticket_id=self.ticket_id, store=self.store,
            update_status=True,
        )
        self.assertEqual(state.current_stage, "terminado")

        # Verificar trazabilidad completa
        entries = self.store.get_trazabilidad(self.ticket_id)
        approval_nodes = [e for e in entries if "approval_response" in e.node_id]
        self.assertGreaterEqual(len(approval_nodes), 3,
                               f"Esperaba al menos 3 approval_response en trazabilidad, obtuve {len(approval_nodes)}")

    # ── Conflictos en pipeline completo ────────────────────────────────

    def test_pipeline_detects_and_resolves_conflicts(self):
        """Pipeline completo debe detectar y resolver conflictos."""
        # Crear drafts con contenido que dispara conflictos
        self.store._connection.execute("DELETE FROM rfp_drafts WHERE ticket_id = ?", (self.ticket_id,))
        self.store._connection.commit()

        _add_draft(self.store, self.ticket_id, "revenue",
                   "Proponemos un presupuesto ajustado con recorte de gastos y cost saving")
        _add_draft(self.store, self.ticket_id, "clinical",
                   "Necesitamos más personal y acceso rápido sin demora a los datos")
        _add_draft(self.store, self.ticket_id, "compliance",
                   "Es requisito obligatorio. Se requiere inversión en cumplimiento.")

        # Ejecutar pipeline
        state = run_approval_pipeline(
            ticket_id=self.ticket_id, store=self.store, update_status=True,
        )

        # Aprobar todos
        for dept in DEPARTMENTS_PART2:
            process_approval_response(
                self.ticket_id, dept, "approved", store=self.store,
            )

        # Reanudar
        state = resume_approval_pipeline(
            ticket_id=self.ticket_id, store=self.store, update_status=True,
        )

        # Debe haber conflictos registrados
        conflicts = self.store.get_conflicts(self.ticket_id)
        self.assertGreater(len(conflicts), 0,
                          f"Esperaba al menos 1 conflicto, obtuve {len(conflicts)}")

        # El árbitro debe ser Dra. Sandra Okonkwo
        for c in conflicts:
            self.assertEqual(c.resolved_by, ARBITER_NAME)

    # ── Estados del ticket ─────────────────────────────────────────────

    def test_ticket_status_esperando_aprobacion(self):
        """El ticket debe pasar a esperando_aprobacion."""
        run_approval_pipeline(
            ticket_id=self.ticket_id, store=self.store, update_status=True,
        )
        ticket = self.store.get_ticket(self.ticket_id)
        self.assertEqual(ticket.status, "esperando_aprobacion")

    def test_ticket_status_terminado_after_all_approved(self):
        """El ticket debe pasar a terminado tras completar el pipeline."""
        run_approval_pipeline(
            ticket_id=self.ticket_id, store=self.store, update_status=True,
        )
        for dept in DEPARTMENTS_PART2:
            process_approval_response(
                self.ticket_id, dept, "approved", store=self.store,
            )
        resume_approval_pipeline(
            ticket_id=self.ticket_id, store=self.store, update_status=True,
        )

        ticket = self.store.get_ticket(self.ticket_id)
        self.assertEqual(ticket.status, "terminado")

    # ── Trazabilidad del pipeline completo ─────────────────────────────

    def test_pipeline_full_trazabilidad(self):
        """El pipeline completo debe registrar trazabilidad en cada paso."""
        run_approval_pipeline(
            ticket_id=self.ticket_id, store=self.store, update_status=True,
        )

        # Aprobar todos
        for dept in DEPARTMENTS_PART2:
            process_approval_response(
                self.ticket_id, dept, "approved", store=self.store,
            )

        resume_approval_pipeline(
            ticket_id=self.ticket_id, store=self.store, update_status=True,
        )

        entries = self.store.get_trazabilidad(self.ticket_id)
        self.assertGreaterEqual(len(entries), 6,  # 3 approval_request + 3 responses + final
                               f"Esperaba al menos 6 entries de trazabilidad, obtuve {len(entries)}")

        # Verificar que hay entries de approval_request, approval_response y final
        node_types = {e.node_id.split(".")[0] for e in entries}
        self.assertIn("approval_request", node_types,
                      f"No se encontró approval_request en trazabilidad. Tipos: {node_types}")
        self.assertIn("approval_response", node_types,
                      f"No se encontró approval_response en trazabilidad. Tipos: {node_types}")

    # ── run_approval_pipeline_sync ─────────────────────────────────────

    def test_run_approval_pipeline_sync(self):
        """run_approval_pipeline_sync debe retornar dict serializable."""
        result = run_approval_pipeline_sync(
            ticket_id=self.ticket_id, store=self.store,
        )
        self.assertIn("ticket_id", result)
        self.assertIn("current_stage", result)
        self.assertIn("department_status", result)
        self.assertEqual(result["ticket_id"], self.ticket_id)


class TestPart3EdgeCases(unittest.TestCase):
    """Tests para casos borde de la Parte 3."""

    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(self.db_fd)
        self.store = SQLiteRFPStore(self.db_path)
        self.ticket_id = "test-p3-edge-001"

    def tearDown(self):
        self.store.close()
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_pipeline_without_ticket_raises(self):
        """Ejecutar pipeline con ticket inexistente debe levantar excepción."""
        with self.assertRaises(ValueError):
            run_approval_pipeline(
                ticket_id="nonexistent",
                store=self.store,
                update_status=True,
            )

    def test_pipeline_without_drafts_raises(self):
        """Ejecutar pipeline sin drafts debe levantar excepción."""
        _make_ticket(self.store, self.ticket_id, status="borrador_completo")
        with self.assertRaises(ValueError):
            run_approval_pipeline(
                ticket_id=self.ticket_id,
                store=self.store,
                update_status=True,
            )

    def test_pipeline_invalid_status_raises(self):
        """Ticket en estado inválido debe levantar excepción."""
        _make_ticket(self.store, self.ticket_id, status="analizando")
        # No drafts, pero debería fallar primero por estado inválido
        with self.assertRaises(ValueError):
            run_approval_pipeline(
                ticket_id=self.ticket_id,
                store=self.store,
                update_status=True,
            )

    def test_resume_without_state_raises(self):
        """Reanudar pipeline sin estado guardado debe levantar excepción."""
        _make_ticket(self.store, self.ticket_id, status="borrador_completo")
        with self.assertRaises(ValueError):
            resume_approval_pipeline(
                ticket_id=self.ticket_id,
                store=self.store,
            )

    def test_process_approval_invalid_status_raises(self):
        """Status inválido en process_approval_response debe levantar excepción."""
        _make_ticket(self.store, self.ticket_id, status="esperando_aprobacion")
        with self.assertRaises(ValueError):
            process_approval_response(
                self.ticket_id, "revenue", "invalid_status",
                store=self.store,
            )

    def test_department_drafts_override(self):
        """Usar department_drafts_override para pruebas."""
        _make_ticket(self.store, self.ticket_id, status="borrador_completo")

        drafts_override = {
            "revenue": {"content": "Override Revenue", "iteration": 0},
            "clinical": {"content": "Override Clinical", "iteration": 0},
            "compliance": {"content": "Override Compliance", "iteration": 1},
        }

        state = run_approval_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
            department_drafts_override=drafts_override,
        )
        self.assertIsNotNone(state)
        self.assertEqual(state.current_stage, "esperando_aprobacion")

        # Aprobar todo
        for dept in DEPARTMENTS_PART2:
            process_approval_response(
                self.ticket_id, dept, "approved", store=self.store,
            )

        # Insertar los drafts override en DB para que resume_approval_pipeline los encuentre
        for dept, info in drafts_override.items():
            _add_draft(self.store, self.ticket_id, dept,
                       info["content"], iteration=info["iteration"])

        state = resume_approval_pipeline(
            ticket_id=self.ticket_id, store=self.store, update_status=True,
        )
        self.assertEqual(state.current_stage, "terminado")

        # Verificar que el documento usó los drafts override
        doc = self.store.get_final_document(self.ticket_id)
        self.assertIsNotNone(doc)
        self.assertIn("Override Revenue", doc.content)


if __name__ == "__main__":
    unittest.main()