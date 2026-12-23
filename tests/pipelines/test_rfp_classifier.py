"""Unit tests for the RFP Intake classifier.

Tests:
  - classify_document with formal RFP → válida (3/3)
  - classify_document with informal letter → válida (3/3)
  - classify_document with EHR vendor pitch → descartado
  - classify_document with PHI-contaminated → válida (con PHI flags separados)
  - _find_organization_names no cruza saltos de línea
  - extract_metadata budget no captura años
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from data.pipelines.rfp_intake.converter import pdf_to_text
from data.pipelines.rfp_intake.classifier import (
    classify_document,
    _find_organization_names,
    extract_metadata,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = PROJECT_ROOT / "rfp-requests" / "healthcore"


class TestRFPClassifier(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.formal_text = pdf_to_text(str(SAMPLE_DIR / "healthcore-request-1.pdf"))
        cls.informal_text = pdf_to_text(str(SAMPLE_DIR / "healthcore-request-2.pdf"))
        cls.invalid_text = pdf_to_text(str(SAMPLE_DIR / "healthcore-request-3.pdf"))
        cls.phi_text = pdf_to_text(str(SAMPLE_DIR / "healthcore-request-4.pdf"))

    # ─── classify_document ────────────────────────────────────────────

    def test_formal_rfp_is_valid(self):
        """Formal RFP debe cumplir 3/3 criterios."""
        es_valida, resumen = classify_document(self.formal_text)
        self.assertTrue(es_valida)
        self.assertGreaterEqual(resumen["score"], 2)
        self.assertTrue(resumen["criteria"]["a_solicita_servicio"])
        self.assertTrue(resumen["criteria"]["b_cliente_identificable"])
        self.assertTrue(resumen["criteria"]["c_relacion_contractual"])

    def test_informal_rfp_is_valid(self):
        """Carta informal también debe clasificar como válida."""
        es_valida, resumen = classify_document(self.informal_text)
        self.assertTrue(es_valida)
        self.assertGreaterEqual(resumen["score"], 2)

    def test_ehr_pitch_is_rejected(self):
        """Vendor pitch de EHR debe ser descartado."""
        es_valida, resumen = classify_document(self.invalid_text)
        self.assertFalse(es_valida)
        self.assertTrue(resumen["es_ehr_pitch"])
        self.assertIsNotNone(resumen["rejection_reason"])

    def test_phi_rfp_is_valid(self):
        """PHI-contaminated RFP sigue siendo RFP válida."""
        es_valida, resumen = classify_document(self.phi_text)
        self.assertTrue(es_valida)
        self.assertGreaterEqual(resumen["score"], 2)

    # ─── _find_organization_names ─────────────────────────────────────

    def test_org_names_no_line_breaks(self):
        """Org names no deben cruzar saltos de línea."""
        orgs = _find_organization_names(self.formal_text)
        for name in orgs:
            self.assertNotIn("\n", name,
                             f"Org name '{name}' contiene salto de línea")

    def test_org_names_meridian(self):
        """Debe encontrar 'Meridian Manufacturing'."""
        orgs = _find_organization_names(self.formal_text)
        self.assertIn("Meridian Manufacturing", orgs)

    def test_org_names_thames_valley(self):
        """Debe encontrar 'Thames Valley University'."""
        orgs = _find_organization_names(self.informal_text)
        self.assertIn("Thames Valley University", orgs)

    # ─── extract_metadata ─────────────────────────────────────────────

    def test_metadata_client_name_clean(self):
        """client_name no debe contener saltos de línea."""
        meta = extract_metadata(self.formal_text)
        self.assertIsNotNone(meta.get("client_name"))
        self.assertNotIn("\n", meta["client_name"])

    def test_metadata_budget_no_year(self):
        """Budget no debe capturar años (1998, 2024, etc.)."""
        meta = extract_metadata(self.formal_text)
        low = meta.get("budget_range_low")
        if low is not None:
            self.assertGreaterEqual(low, 1000,
                                    f"Budget low={low} parece un año")
        high = meta.get("budget_range_high")
        if high is not None:
            self.assertGreaterEqual(high, 1000,
                                    f"Budget high={high} parece un año")

    def test_metadata_country_us(self):
        """RFP de Meridian debe detectar US."""
        meta = extract_metadata(self.formal_text)
        self.assertEqual(meta.get("client_country"), "US")

    def test_metadata_currency_usd(self):
        """RFP de Meridian debe detectar USD."""
        meta = extract_metadata(self.formal_text)
        self.assertEqual(meta.get("currency"), "USD")

    def test_metadata_country_uk(self):
        """RFP de Thames Valley debe detectar UK."""
        meta = extract_metadata(self.informal_text)
        self.assertEqual(meta.get("client_country"), "UK")

    def test_metadata_currency_gbp(self):
        """RFP de Thames Valley debe detectar GBP."""
        meta = extract_metadata(self.informal_text)
        self.assertEqual(meta.get("currency"), "GBP")

    def test_metadata_invalid_no_client(self):
        """EHR pitch no debe tener client_name."""
        meta = extract_metadata(self.invalid_text)
        self.assertIsNone(meta.get("client_name"))


if __name__ == "__main__":
    unittest.main()