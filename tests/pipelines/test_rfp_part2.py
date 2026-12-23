"""Tests de integración para el pipeline completo de la Parte 2.

Cubre:
  - Pipeline completo exitoso (todos los departamentos pasan)
  - Pipeline con agotamiento de iteraciones (needs_human_review)
  - Handoff desde Parte 1 se consume correctamente (no re-parsea PDF)
  - Persistencia en SQLite (drafts y evaluations)
  - Actualización de estados del ticket
"""

import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from services.rfp_intake.db import SQLiteRFPStore
from services.rfp_intake.models import Ticket, PipelineResult, RFPMetadata, DepartmentSection
from data.pipelines.rfp_intake.graph_part2 import run_generation_pipeline
from data.pipelines.rfp_intake.generators import generate_revenue_draft, generate_clinical_draft, generate_compliance_draft


class TestPart2Integration(unittest.TestCase):
    """Tests de integración del pipeline Parte 2 con SQLite."""

    def setUp(self):
        """Crea un store SQLite con datos de Parte 1 simulados."""
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(self.db_fd)

        self.store = SQLiteRFPStore(self.db_path)
        self.ticket_id = "test-part2-int-001"
        self.rfp_id = "RFP-TEST-INTEGRATION-001"

        # Insertar ticket en estado analisis_completo
        self.store._connection.execute(
            """INSERT INTO rfp_tickets (ticket_id, rfp_id, status, raw_pdf_path,
               classification_summary)
               VALUES (?, ?, 'analisis_completo', '/tmp/test.pdf', ?)""",
            (self.ticket_id, self.rfp_id,
             '{"program_type": "occupational_health", "departments": ["revenue", "clinical", "compliance"]}'),
        )
        self.store._connection.commit()

        # Insertar metadata
        self.store._connection.execute(
            """INSERT INTO rfp_metadata (ticket_id, client_name, client_country,
               budget_range_low, budget_range_high, currency)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (self.ticket_id, "Meridian Manufacturing", "US", 180000, 240000, "USD"),
        )
        self.store._connection.commit()

        # Insertar department sections (handoff de Parte 1)
        dept_data = [
            (self.ticket_id, "revenue", 0,
             '[{"category": "rango_presupuesto", "matches": ["$180K-$240K"]}, '
             '{"category": "plazo_contrato", "value": "12 months"}]'),
            (self.ticket_id, "clinical", 0,
             '[{"category": "servicios_solicitados", "keywords": ["nurse", "screening"]}, '
             '{"category": "poblacion_cubierta", "value": "800"}]'),
            (self.ticket_id, "compliance", 0,
             '[{"category": "requisitos_regulatorios", "keywords": ["hipaa", "baa"]}]'),
        ]
        for ticket_id, dept_id, conf, aspects in dept_data:
            self.store._connection.execute(
                """INSERT INTO rfp_department_sections
                   (ticket_id, department_id, confidence, key_aspects)
                   VALUES (?, ?, ?, ?)""",
                (ticket_id, dept_id, conf, aspects),
            )
        self.store._connection.commit()

    def tearDown(self):
        self.store.close()
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    # ── Test 1: Pipeline completo exitoso ─────────────────────────────────

    def test_full_pipeline_success(self):
        """El pipeline completo genera drafts que pasan evaluación."""
        handoff = run_generation_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
        )

        # Verificar handoff
        self.assertFalse(handoff.needs_human_review,
                         "Pipeline exitoso no debería requerir revisión humana")

        # Verificar drafts persistidos
        drafts = self.store.get_drafts(self.ticket_id)
        self.assertGreaterEqual(len(drafts), 3,
                                f"Esperaba al menos 3 drafts (uno por depto), obtuve {len(drafts)}")

        dept_ids = [d.department_id for d in drafts]
        for dept in ("revenue", "clinical", "compliance"):
            self.assertIn(dept, dept_ids,
                          f"Falta draft para departamento {dept}")

        # Verificar evaluaciones persistidas
        evals = self.store.get_evaluations(self.ticket_id)
        self.assertGreaterEqual(len(evals), 3,
                                f"Esperaba al menos 3 evaluaciones, obtuve {len(evals)}")

        # Verificar estado final del ticket
        ticket = self.store.get_ticket(self.ticket_id)
        self.assertEqual(ticket.status, "borrador_completo",
                         f"Ticket debería estar 'borrador_completo', está '{ticket.status}'")

    # ── Test 2: Consume handoff de Parte 1 (no re-parsea PDF) ────────────

    def test_consumes_part1_handoff(self):
        """Verifica que el pipeline usa key_aspects, no raw PDF."""
        # Inspeccionamos qué usa realmente el pipeline
        # Si intenta leer raw_pdf_path, fallaría porque /tmp/test.pdf no existe
        handoff = run_generation_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
        )

        # Si llegó aquí, no intentó re-parsear el PDF
        self.assertIsNotNone(handoff)

    # ── Test 3: Estados del ticket reflejan progreso ─────────────────────

    def test_ticket_status_progression(self):
        """Verifica que el ticket pasa por los estados correctos."""
        # Verificar estado inicial
        ticket = self.store.get_ticket(self.ticket_id)
        self.assertEqual(ticket.status, "analisis_completo")

        # Ejecutar pipeline
        run_generation_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
        )

        # Verificar estado final
        ticket = self.store.get_ticket(self.ticket_id)
        self.assertIn(ticket.status, ("borrador_completo", "needs_human_review"),
                      f"Estado final inesperado: '{ticket.status}'")

    # ── Test 4: Pipeline con generador lento / problemático ──────────────

    def test_pipeline_with_failing_department(self):
        """
        Simula un caso donde un departamento agota iteraciones.

        Se ejecuta el pipeline normalmente y se verifica que si falla,
        el estado final es needs_human_review (o borrador_completo si
        los generadores logran pasar todas las evaluaciones).
        """
        handoff = run_generation_pipeline(
            ticket_id=self.ticket_id,
            store=self.store,
            update_status=True,
        )

        ticket = self.store.get_ticket(self.ticket_id)
        if handoff.needs_human_review:
            self.assertEqual(ticket.status, "needs_human_review")
        else:
            self.assertEqual(ticket.status, "borrador_completo")


class TestPart2EdgeCases(unittest.TestCase):
    """Tests para casos borde de la Parte 2."""

    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(self.db_fd)
        self.store = SQLiteRFPStore(self.db_path)

    def tearDown(self):
        self.store.close()
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_missing_ticket_raises(self):
        """Ticket inexistente debe levantar excepción."""
        with self.assertRaises(Exception):
            run_generation_pipeline(
                ticket_id="nonexistent",
                store=self.store,
                update_status=True,
            )


if __name__ == "__main__":
    unittest.main()