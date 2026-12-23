"""Unit tests for the RFP Intake department workers.

Tests:
  - Revenue worker produces structured output for valid RFPs
  - Clinical worker detects PHI when present  
  - Compliance worker rates BAA/DPA coverage
  - Workers return empty/graceful for invalid documents
"""

from __future__ import annotations

import unittest
from pathlib import Path

from data.pipelines.rfp_intake.converter import pdf_to_text
from data.pipelines.rfp_intake.workers import (
    revenue_worker,
    clinical_worker,
    compliance_worker,
    run_all_workers,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = PROJECT_ROOT / "rfp-requests" / "healthcore"


class TestRFPWorkers(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.formal_text = pdf_to_text(str(SAMPLE_DIR / "healthcore-request-1.pdf"))
        cls.phi_text = pdf_to_text(str(SAMPLE_DIR / "healthcore-request-4.pdf"))
        cls.invalid_text = pdf_to_text(str(SAMPLE_DIR / "healthcore-request-3.pdf"))

    # ─── Revenue Cycle ────────────────────────────────────────────────

    def test_revenue_cycle_has_key_aspects(self):
        """Revenue debe extraer aspectos clave."""
        section = revenue_worker(self.formal_text, self.formal_text)
        self.assertEqual(section.department_id, "revenue")
        self.assertGreater(len(section.key_aspects), 0)
        self.assertGreater(section.confidence, 0.5)

    def test_revenue_cycle_summary(self):
        """Revenue debe tener resumen."""
        section = revenue_worker(self.formal_text, self.formal_text)
        self.assertIsNotNone(section.summary)
        self.assertGreater(len(section.summary), 10)

    # ─── Clinical Operations ──────────────────────────────────────────

    def test_clinical_has_key_aspects(self):
        """Clinical debe extraer aspectos clave."""
        section = clinical_worker(self.formal_text, self.formal_text)
        self.assertEqual(section.department_id, "clinical")
        self.assertGreater(len(section.key_aspects), 0)
        self.assertGreater(section.confidence, 0.5)

    def test_clinical_no_phi_in_clean_doc(self):
        """Clinical no debe detectar PHI en RFP limpia."""
        section = clinical_worker(self.formal_text, self.formal_text)
        self.assertFalse(section.contains_phi)

    def test_clinical_detects_phi(self):
        """Clinical debe detectar PHI en RFP contaminada."""
        section = clinical_worker(self.phi_text, self.phi_text)
        self.assertTrue(section.contains_phi)

    # ─── Compliance ───────────────────────────────────────────────────

    def test_compliance_has_aspects(self):
        """Compliance debe extraer aspectos clave."""
        section = compliance_worker(self.formal_text, self.formal_text)
        self.assertEqual(section.department_id, "compliance")
        self.assertGreater(len(section.key_aspects), 0)

    def test_compliance_detects_baa(self):
        """Compliance debe mencionar BAA si está en el texto."""
        section = compliance_worker(self.formal_text, self.formal_text)
        # key_aspects son dicts con 'keywords' o 'value'
        aspects_text = " ".join(
            " ".join(a.get("keywords", [])) + " " + a.get("value", "")
            for a in section.key_aspects
        ).lower()
        self.assertIn("baa", aspects_text)

    def test_compliance_detects_phi(self):
        """Compliance debe detectar PHI en RFP contaminada."""
        section = compliance_worker(self.phi_text, self.phi_text)
        self.assertTrue(section.contains_phi)

    # ─── run_all_workers ──────────────────────────────────────────────

    def test_run_all_workers_returns_three(self):
        """run_all_workers debe devolver 3 secciones."""
        sections = run_all_workers(self.formal_text)
        self.assertEqual(len(sections), 3)
        dept_ids = {s.department_id for s in sections}
        self.assertEqual(dept_ids, {"revenue", "clinical", "compliance"})

    def test_run_all_workers_phi_detection(self):
        """En RFP contaminada, al menos un worker detecta PHI."""
        sections = run_all_workers(self.phi_text)
        self.assertTrue(any(s.contains_phi for s in sections))

    def test_run_all_workers_invalid_doc(self):
        """Workers deben manejar documentos inválidos sin crash."""
        sections = run_all_workers(self.invalid_text)
        self.assertEqual(len(sections), 3)
        # Pueden tener confidence baja
        for s in sections:
            self.assertIsNotNone(s.summary)


if __name__ == "__main__":
    unittest.main()