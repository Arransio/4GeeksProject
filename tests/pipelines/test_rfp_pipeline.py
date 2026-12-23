"""Integration tests for the RFP Intake pipeline (end-to-end).

Tests the full pipeline via run_rfp_pipeline_sync(),
which creates a real SQLite store and processes actual PDFs.

Scenarios:
  1. Formal RFP → analisis_completo, 3 departments, metadata correct
  2. Informal letter → analisis_completo, UK/GBP detected 
  3. EHR vendor pitch → descartado
  4. PHI contaminated → analisis_completo, phi-detected flag
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from data.pipelines.rfp_intake.graph import run_rfp_pipeline_sync
from services.rfp_intake.db import SQLiteRFPStore

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = PROJECT_ROOT / "rfp-requests" / "healthcore"
TEST_DB = str(PROJECT_ROOT / "test_rfp_intake.sqlite3")


class TestRFPPipeline(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # Usar DB de test separada
        cls._db_path = TEST_DB
        cls.store = SQLiteRFPStore(cls._db_path)

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        if os.path.exists(cls._db_path):
            os.remove(cls._db_path)

    def tearDown(self):
        # Clean tickets between tests
        self.store._connection.execute("DELETE FROM rfp_tickets")
        self.store._connection.execute("DELETE FROM rfp_metadata")
        self.store._connection.execute("DELETE FROM rfp_department_sections")
        self.store._connection.execute("DELETE FROM rfp_compliance_flags")
        self.store._connection.commit()

    def _run_pipeline(self, ticket_id, filename):
        return run_rfp_pipeline_sync(
            ticket_id,
            str(SAMPLE_DIR / filename),
            store=self.store,
        )

    # ─── Test 1: Formal RFP ───────────────────────────────────────────

    def test_formal_rfp_completes(self):
        """Formal RFP debe terminar en analisis_completo."""
        result = self._run_pipeline("t1-formal", "healthcore-request-1.pdf")
        self.assertEqual(result.ticket.status, "analisis_completo")

    def test_formal_rfp_metadata(self):
        """Formal RFP debe tener metadata correcta."""
        result = self._run_pipeline("t2-formal-meta", "healthcore-request-1.pdf")
        m = result.metadata
        self.assertIsNotNone(m)
        self.assertEqual(m.client_name, "Meridian Manufacturing")
        self.assertEqual(m.client_country, "US")
        self.assertEqual(m.currency, "USD")
        self.assertIsNotNone(m.readability_flesch)
        self.assertIsNotNone(m.word_count)

    def test_formal_rfp_budget(self):
        """Formal RFP debe tener budget detectado."""
        result = self._run_pipeline("t3-formal-budget", "healthcore-request-1.pdf")
        m = result.metadata
        self.assertIsNotNone(m.budget_range_low)
        self.assertIsNotNone(m.budget_range_high)
        self.assertGreater(m.budget_range_low, 1000)  # no year
        self.assertGreater(m.budget_range_high, m.budget_range_low)

    def test_formal_rfp_departments(self):
        """Formal RFP debe tener 3 secciones de departamento."""
        result = self._run_pipeline("t4-formal-depts", "healthcore-request-1.pdf")
        self.assertEqual(len(result.department_sections), 3)
        dept_ids = {s.department_id for s in result.department_sections}
        self.assertEqual(dept_ids, {"revenue", "clinical", "compliance"})

    def test_formal_rfp_no_phi(self):
        """Formal RFP no debe tener flags PHI."""
        result = self._run_pipeline("t5-formal-nophi", "healthcore-request-1.pdf")
        phi_flags = [f for f in result.compliance_flags if f.flag_type == "phi-detected"]
        self.assertEqual(len(phi_flags), 0)

    # ─── Test 2: Informal RFP ─────────────────────────────────────────

    def test_informal_rfp_completes(self):
        """RFP informal (carta) debe terminar en analisis_completo."""
        result = self._run_pipeline("t6-informal", "healthcore-request-2.pdf")
        self.assertEqual(result.ticket.status, "analisis_completo")

    def test_informal_rfp_uk_gbp(self):
        """RFP informal debe detectar UK/GBP."""
        result = self._run_pipeline("t7-informal-uk", "healthcore-request-2.pdf")
        m = result.metadata
        self.assertEqual(m.client_country, "UK")
        self.assertEqual(m.currency, "GBP")

    def test_informal_rfp_client(self):
        """RFP informal debe detectar Thames Valley University."""
        result = self._run_pipeline("t8-informal-client", "healthcore-request-2.pdf")
        self.assertIsNotNone(result.metadata.client_name)

    # ─── Test 3: Invalid EHR Pitch ────────────────────────────────────

    def test_invalid_ehr_pitch_rejected(self):
        """EHR pitch debe ser descartado."""
        result = self._run_pipeline("t9-invalid", "healthcore-request-3.pdf")
        self.assertEqual(result.ticket.status, "descartado")
        self.assertIsNotNone(result.ticket.rejection_reason)

    def test_invalid_ehr_no_departments(self):
        """EHR pitch no debe tener departamentos."""
        result = self._run_pipeline("t10-invalid-nodep", "healthcore-request-3.pdf")
        self.assertEqual(len(result.department_sections), 0)

    # ─── Test 4: PHI Contaminated ─────────────────────────────────────

    def test_phi_contaminated_detected(self):
        """RFP con PHI debe tener flag phi-detected."""
        result = self._run_pipeline("t11-phi", "healthcore-request-4.pdf")
        self.assertEqual(result.ticket.status, "analisis_completo")
        phi_flags = [f for f in result.compliance_flags if f.flag_type == "phi-detected"]
        self.assertGreater(len(phi_flags), 0)
        self.assertEqual(phi_flags[0].severity, "critical")

    def test_phi_contaminated_all_workers_detect(self):
        """En RFP con PHI, todos los workers deben detectar PHI."""
        result = self._run_pipeline("t12-phi-all", "healthcore-request-4.pdf")
        for s in result.department_sections:
            self.assertTrue(
                s.contains_phi,
                f"Worker {s.department_id} no detectó PHI",
            )

    # ─── Test 5: DB persistence ───────────────────────────────────────

    def test_pipeline_persists_to_db(self):
        """Pipeline debe persistir metadata, sections y flags en DB."""
        result = self._run_pipeline("t13-db-check", "healthcore-request-1.pdf")
        ticket_id = result.ticket.ticket_id

        # Metadata
        meta = self.store.get_pipeline_result(ticket_id)
        self.assertIsNotNone(meta)

        # Verify via direct store queries
        row = self.store._connection.execute(
            "SELECT * FROM rfp_metadata WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["client_name"], "Meridian Manufacturing")

        sections = self.store._connection.execute(
            "SELECT * FROM rfp_department_sections WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchall()
        self.assertEqual(len(sections), 3)

        flags_count = self.store._connection.execute(
            "SELECT count(*) as cnt FROM rfp_compliance_flags WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()["cnt"]
        self.assertEqual(flags_count, 0)


if __name__ == "__main__":
    unittest.main()