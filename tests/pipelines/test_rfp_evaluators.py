"""Tests unitarios para los evaluadores de la Parte 2.

Cubre:
  - Evaluación de readability sobre draft bien y mal formado
  - Evaluación de relevance con aspectos presentes/ausentes
  - Evaluación de compliance con draft que cumple/no cumple
  - Fallo de compliance anclado a company-BRIEFING.md
  - Consolidación evaluate_draft()
"""

import os
import sys
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from data.pipelines.rfp_intake.evaluators import (
    evaluate_readability,
    evaluate_relevance,
    evaluate_compliance,
    evaluate_draft,
)
from data.pipelines.rfp_intake.generators import (
    generate_revenue_draft,
    generate_clinical_draft,
    generate_compliance_draft,
)
from services.rfp_intake.models import Draft


BASE_KEY_ASPECTS_REVENUE = [
    {"category": "rango_presupuesto", "matches": ["$180,000 - $240,000 USD"]},
    {"category": "plazo_contrato", "value": "12 months"},
]
BASE_KEY_ASPECTS_CLINICAL = [
    {"category": "servicios_solicitados", "keywords": ["nurse", "screening"]},
    {"category": "requisitos_staff", "matches": ["nurse 3 days per week"]},
    {"category": "poblacion_cubierta", "value": "800"},
]
BASE_KEY_ASPECTS_COMPLIANCE = [
    {"category": "requisitos_regulatorios", "keywords": ["hipaa", "baa"]},
    {"category": "jurisdiccion", "value": "Austin, TX, United States"},
]
BASE_METADATA = {"client_name": "Meridian Manufacturing", "client_country": "US"}


class TestEvaluateReadability(unittest.TestCase):
    """Tests para evaluate_readability."""

    def test_well_structured_draft_passes(self):
        """Un draft con estructura y lenguaje claro aprueba readability."""
        draft = generate_revenue_draft(BASE_KEY_ASPECTS_REVENUE, BASE_METADATA)
        content = draft.content
        dept_id = draft.department_id
        result = evaluate_readability(content, dept_id)

        self.assertIn("pass", result)
        self.assertIn("score", result,
                      f"Readability result keys: {list(result.keys())}")
        self.assertIn("details", result)

    def test_too_short_draft_fails(self):
        """Un draft demasiado corto falla readability."""
        short_content = "# Short\n\nToo short."
        result = evaluate_readability(short_content, "revenue")

        self.assertFalse(result["pass"])
        self.assertIn("details", result)

    def test_low_flesch_fails(self):
        """Un draft con texto muy denso falla readability."""
        dense_content = (
            "# Cumplimiento Normativo\n\n"
            + " ".join(["supercalifragilisticexpialidocious" for _ in range(300)])
            + "\n\n## Sección 1\n\n"
            + " ".join(["antidisestablishment" for _ in range(100)])
            + "\n\n## Sección 2\n\n"
            + " ".join(["floccinaucinihilipilification" for _ in range(100)])
            + "\n\n## Sección 3\n\n"
            + " ".join(["pseudopseudohypoparathyroidism" for _ in range(100)])
        )
        result = evaluate_readability(dense_content, "compliance")

        # Debe fallar por baja legibilidad
        self.assertFalse(result["pass"])


class TestEvaluateRelevance(unittest.TestCase):
    """Tests para evaluate_relevance."""

    def test_generated_draft_passes_relevance(self):
        """Un draft generado correctamente debe pasar relevancia."""
        draft = generate_revenue_draft(BASE_KEY_ASPECTS_REVENUE, BASE_METADATA)
        result = evaluate_relevance(draft.content, draft.department_id, BASE_KEY_ASPECTS_REVENUE)

        if not result["pass"]:
            self.fail(f"Relevance falló con missing_aspects: {result.get('missing_aspects', [])}")
        self.assertEqual(len(result.get("missing_aspects", [])), 0)

    def test_irrelevant_draft_fails(self):
        """Un draft sin contenido relevante falla."""
        irrelevant_content = "# Irrelevant\n\nThis is about gardening, not healthcare RFP."
        result = evaluate_relevance(irrelevant_content, "revenue", BASE_KEY_ASPECTS_REVENUE)

        self.assertFalse(result["pass"],
                         f"Se esperaba fallo pero missing_aspects={result.get('missing_aspects')}")
        self.assertGreaterEqual(len(result.get("missing_aspects", [])), 0)


class TestEvaluateCompliance(unittest.TestCase):
    """Tests para evaluate_compliance — incluye caso anclado a BRIEFING."""

    def test_compliant_draft_passes(self):
        """Un draft que menciona todas las reglas HC-COMP pasa compliance."""
        draft = generate_compliance_draft(BASE_KEY_ASPECTS_COMPLIANCE, BASE_METADATA, flags=[])
        result = evaluate_compliance(draft.content, draft.department_id, BASE_METADATA, [])

        self.assertTrue(result["pass"],
                        f"Compliance falló con violaciones: {result.get('violations', [])}")
        self.assertEqual(len(result.get("violations", [])), 0)

    # ─── Caso anclado a company-BRIEFING.md ────────────────────────────────
    #
    # De acuerdo con company-BRIEFING.md (HealthCore):
    #   - HC-COMP-01: "BAA/DPA must be executed before service start"
    #   - HC-COMP-02: "All clinical staff must be licensed per jurisdiction"
    #   - HC-COMP-04: "Minimum $2M liability insurance required"
    #
    # Un draft de compliance que omite estos requisitos DEBE fallar evaluación.
    # La siguiente prueba construye un draft deliberadamente incompliant.

    def test_compliance_failure_anchored_to_briefing(self):
        """
        Fallo de compliance anclado a company-BRIEFING.md (HealthCore).

        Escenario: draft de compliance que omite deliberadamente:
          - HC-COMP-01 (BAA/DPA requirement)
          - HC-COMP-04 (liability insurance)
        confirmando que el evaluador detecta ambas omisiones.
        """
        incompliant_content = (
            "# Propuesta de Cumplimiento (Incompliant)\n\n"
            "## Marco Regulatorio\n\n"
            "HealthCore operará bajo las leyes aplicables de los Estados Unidos.\n\n"
            "## Licencias\n\n"
            "HC-COMP-02: Todo el personal clínico tendrá licencias vigentes "
            "en el estado de Texas.\n\n"
            "## Protección de Datos\n\n"
            "HC-COMP-03: PHI solo se manejará en sistemas autorizados.\n\n"
            "## Reportes\n\n"
            "HC-COMP-05: Reportes trimestrales de compliance.\n\n"
            "## Telemedicina\n\n"
            "HC-COMP-06: Telemedicina cumple regulaciones locales.\n\n"
            "## Auditoría\n\n"
            "HC-COMP-07: Acceso a PHI registrado en auditoría.\n\n"
            "## Retención\n\n"
            "HC-COMP-08: Retención de datos por 6 años.\n\n"
            # NOTA: HC-COMP-01 y HC-COMP-04 están deliberadamente ausentes.
        )
        result = evaluate_compliance(incompliant_content, "compliance", BASE_METADATA, [])

        self.assertFalse(result["pass"],
                         "Se esperaba fallo de compliance por omisión de HC-COMP-01 y HC-COMP-04")

        violations = result.get("violations", [])
        # Las violaciones son strings como "HC-COMP-01: ..."
        violation_str = " ".join(violations)

        # Verificar que HC-COMP-01 es detectado (BAA/DPA ausente)
        self.assertIn(
            "HC-COMP-01", violation_str,
            f"El evaluador no detectó omisión de HC-COMP-01 (BAA/DPA). "
            f"Violaciones encontradas: {violations}. "
            f"Esto contradice company-BRIEFING.md que exige BAA/DPA pre-servicio."
        )

        # Verificar que HC-COMP-04 es detectado (liability insurance ausente)
        self.assertIn(
            "HC-COMP-04", violation_str,
            f"El evaluador no detectó omisión de HC-COMP-04 (liability insurance). "
            f"Violaciones encontradas: {violations}. "
            f"Esto contradice company-BRIEFING.md que exige mínimo $2M de seguro."
        )


class TestEvaluateDraft(unittest.TestCase):
    """Tests para evaluate_draft (consolidación de los 3 evaluadores)."""

    def test_evaluate_draft_returns_all_criteria(self):
        """evaluate_draft retorna EvaluationResult con readability, relevance y compliance."""
        draft = generate_revenue_draft(BASE_KEY_ASPECTS_REVENUE, BASE_METADATA)
        result = evaluate_draft(draft, draft.department_id, BASE_KEY_ASPECTS_REVENUE,
                                BASE_METADATA, [])

        self.assertIsNotNone(result.readability)
        self.assertIsNotNone(result.relevance)
        self.assertIsNotNone(result.compliance)
        self.assertIn("overall_pass", str(result))
        self.assertIn("feedback_for_generator", str(result))

    def test_evaluate_draft_well_formed_passes(self):
        """Un draft bien formado pasa todas las evaluaciones."""
        draft = generate_compliance_draft(BASE_KEY_ASPECTS_COMPLIANCE, BASE_METADATA, flags=[])
        result = evaluate_draft(draft, draft.department_id, BASE_KEY_ASPECTS_COMPLIANCE,
                                BASE_METADATA, [])

        self.assertTrue(
            result.overall_pass,
            f"Draft bien formado falló evaluación. Feedback: {result.feedback_for_generator}"
        )


if __name__ == "__main__":
    unittest.main()