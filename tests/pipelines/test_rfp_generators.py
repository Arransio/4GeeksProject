"""Tests unitarios para los generadores departamentales (Parte 2).

Cubre:
  - Generación exitosa de revenue draft
  - Generación exitosa de clinical draft
  - Generación exitosa de compliance draft
  - Regeneración con feedback (segunda iteración)
"""

import json
import os
import sys
import unittest

# Asegurar que el proyecto está en sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from services.rfp_intake.models import Draft
from data.pipelines.rfp_intake.generators import (
    generate_revenue_draft,
    generate_clinical_draft,
    generate_compliance_draft,
)


class TestRevenueGenerator(unittest.TestCase):
    """Tests para generate_revenue_draft."""

    def setUp(self):
        self.key_aspects = [
            {
                "category": "keywords_detectados",
                "keywords": ["budget", "cost", "contract_term", "pricing", "payment"],
            },
            {
                "category": "rango_presupuesto",
                "matches": ["$180,000 - $240,000 USD"],
            },
            {
                "category": "plazo_contrato",
                "value": "12 months",
            },
        ]
        self.metadata = {
            "client_name": "Meridian Manufacturing",
            "client_country": "US",
            "budget_range_low": 180000,
            "budget_range_high": 240000,
            "currency": "USD",
        }

    def test_generates_revenue_draft(self):
        """Verifica que genera un borrador de revenue con estructura económica."""
        draft = generate_revenue_draft(self.key_aspects, self.metadata)

        self.assertIsInstance(draft, Draft)
        self.assertEqual(draft.department_id, "revenue")
        self.assertEqual(draft.iteration, 0)
        self.assertIn("Propuesta Económica", draft.content)
        self.assertIn("Meridian Manufacturing", draft.content)
        self.assertIn("180,000", draft.content)  # budget info presente (formato: USD 180,000 - 240,000)
        self.assertIn("12 months", draft.content)  # contract term presente

    def test_generates_with_table_structure(self):
        """Verifica que incluya tabla de estructura de costos."""
        draft = generate_revenue_draft(self.key_aspects, self.metadata)

        # Debe contener tabla markdown
        self.assertIn("| Concepto |", draft.content)
        self.assertIn("| **Total estimado** |", draft.content)

    def test_regenerates_with_feedback(self):
        """Verifica que la re-generación incremente la iteración."""
        prev = Draft(
            department_id="revenue",
            content="Borrador anterior",
            iteration=0,
        )
        draft = generate_revenue_draft(
            self.key_aspects, self.metadata,
            previous_draft=prev,
            feedback="Falta sección de términos contractuales",
        )

        self.assertEqual(draft.iteration, 1)
        self.assertEqual(draft.generator_feedback, "Falta sección de términos contractuales")


class TestClinicalGenerator(unittest.TestCase):
    """Tests para generate_clinical_draft."""

    def setUp(self):
        self.key_aspects = [
            {
                "category": "servicios_solicitados",
                "keywords": [
                    "nurse_practitioner",
                    "screening",
                    "vaccination",
                    "mental_health",
                    "ergonomic",
                ],
            },
            {
                "category": "requisitos_staff",
                "matches": [
                    "nurse practitioner services 3 days per week",
                ],
            },
            {
                "category": "poblacion_cubierta",
                "value": "800",
            },
        ]
        self.metadata = {
            "client_name": "Meridian Manufacturing",
            "client_country": "US",
        }

    def test_generates_clinical_draft(self):
        """Verifica que genera un borrador clínico con estructura de personal."""
        draft = generate_clinical_draft(self.key_aspects, self.metadata)

        self.assertIsInstance(draft, Draft)
        self.assertEqual(draft.department_id, "clinical")
        self.assertIn("Propuesta Clínica", draft.content)
        self.assertIn("Meridian Manufacturing", draft.content)
        self.assertIn("800", draft.content)  # población

    def test_includes_licensing_info(self):
        """Verifica que incluya info de licencias por jurisdicción."""
        draft = generate_clinical_draft(self.key_aspects, self.metadata)

        # US country debería generar nota HIPAA
        self.assertIn("HIPAA", draft.content)


class TestComplianceGenerator(unittest.TestCase):
    """Tests para generate_compliance_draft."""

    def setUp(self):
        self.key_aspects = [
            {
                "category": "requisitos_regulatorios",
                "keywords": ["hipaa", "baa", "compliance", "regulatory", "phi"],
            },
            {
                "category": "jurisdiccion",
                "value": "Austin, TX, United States",
            },
            {
                "category": "requirements",
                "keywords": ["liability_insurance", "licensing", "audit"],
            },
        ]
        self.metadata = {
            "client_name": "Meridian Manufacturing",
            "client_country": "US",
        }

    def test_generates_compliance_draft(self):
        """Verifica que genera un borrador de compliance con reglas."""
        draft = generate_compliance_draft(self.key_aspects, self.metadata, flags=[])

        self.assertIsInstance(draft, Draft)
        self.assertEqual(draft.department_id, "compliance")
        self.assertIn("Cumplimiento Normativo", draft.content)
        self.assertIn("Meridian Manufacturing", draft.content)

    def test_includes_compliance_rules(self):
        """Verifica que incluya las reglas HC-COMP."""
        draft = generate_compliance_draft(self.key_aspects, self.metadata, flags=[])

        for rule_id in ["HC-COMP-01", "HC-COMP-02", "HC-COMP-04"]:
            with self.subTest(rule_id=rule_id):
                self.assertIn(rule_id, draft.content)

    def test_phi_flag_adds_alerts(self):
        """Verifica que flags PHI agreguen alertas adicionales."""
        flags_with_phi = [
            {"flag_type": "phi_detected", "severity": "critical", "description": "PHI detected in document"},
        ]
        draft_clean = generate_compliance_draft(self.key_aspects, self.metadata, flags=[])
        draft_phi = generate_compliance_draft(self.key_aspects, self.metadata, flags=flags_with_phi)

        # Con PHI debe tener más contenido (alerta)
        self.assertIn("ALERTA", draft_phi.content)
        self.assertIn("PHI", draft_phi.content)


if __name__ == "__main__":
    unittest.main()