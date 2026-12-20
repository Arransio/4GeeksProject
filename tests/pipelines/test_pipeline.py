"""Unit tests for the incident executive pipeline transform tasks.

Tests the KPI computation logic (compute_kpis) in complete isolation:
- No database dependencies
- In-memory fixtures shaped like telemetry events from company-BRIEFING.md
- Each test verifies a specific KPI definition from company-BRIEFING.md

KPIs tested (from company-BRIEFING.md §KPIs a Medir):
1. Volumen de incidencias por severidad
2. Tiempo medio de resolución (MTTR)
3. Tasa de cumplimiento de SLA
4. Comportamiento defensivo ante input inválido
5. Cálculo manual contra definición del BRIEFING
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from typing import Any, Dict, List


# Import the pure KPI computation function for isolated unit testing.
# _compute_kpis_pure has no Prefect dependencies (no get_run_logger),
# no database, no I/O — it's a pure transform function.
from data.pipelines.pipeline import (
    SLA_THRESHOLDS,
    _compute_kpis_pure,
)


def _make_incident(
    incident_id: str = "INC-TEST-001",
    title: str = "Incidente de prueba",
    incident_type: str = "Sistemas y accesos",
    severity: str = "Crítica",
    country: str = "Estados Unidos",
    channel: str = "Llamada de clínica",
    responsible_area: str = "Tecnología",
    status: str = "Resuelto",
    created_at: str = "2026-12-01T08:00:00+00:00",
    updated_at: str = "2026-12-02T10:00:00+00:00",
) -> Dict[str, Any]:
    return {
        "incident_id": incident_id,
        "title": title,
        "incident_type": incident_type,
        "severity": severity,
        "country": country,
        "channel": channel,
        "responsible_area": responsible_area,
        "status": status,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _make_resolution_event(
    incident_id: str,
    occurred_at: str = "2026-12-02T08:00:00+00:00",
) -> Dict[str, Any]:
    """Create a status_changed event that marks the incident as resolved."""
    return {
        "incident_id": incident_id,
        "event_type": "status_changed",
        "new_value": "Resuelta",
        "occurred_at": occurred_at,
    }


class TestComputeKPIs(unittest.TestCase):
    """Tests for the compute_kpis task — the core KPI transform.

    All tests use in-memory fixtures (dicts), no database required.
    """

    # ----------------------------------------------------------------
    # KPI: Volumen de incidencias por severidad
    # company-BRIEFING.md: COUNT(*) GROUP BY severity
    # ----------------------------------------------------------------
    def test_severity_volume_kpi(self) -> None:
        """KPI 'Volumen por severidad': must group incidents by severity correctly."""
        incidents = [
            _make_incident("INC-CRIT-001", severity="Crítica", status="Abierto"),
            _make_incident("INC-CRIT-002", severity="Crítica", status="Abierto"),
            _make_incident("INC-ALTA-001", severity="Alta", status="Abierto"),
        ]
        detail, summary = _compute_kpis_pure(incidents, [])

        # Build severity counts from summary
        severity_counts: Dict[str, int] = {}
        for row in summary:
            sev = row["severity"]
            severity_counts[sev] = severity_counts.get(sev, 0) + row["total_incidents"]

        self.assertEqual(severity_counts.get("Crítica", 0), 2)
        self.assertEqual(severity_counts.get("Alta", 0), 1)
        self.assertEqual(len(detail), 3, "Detail should have one row per incident")

    # ----------------------------------------------------------------
    # KPI: Tiempo medio de resolución (MTTR)
    # company-BRIEFING.md: AVG(resolved_at - created_at) por severidad
    # ----------------------------------------------------------------
    def test_mttr_kpi_calculation(self) -> None:
        """KPI 'MTTR': must compute correct average resolution time in seconds."""
        # Incident created at T0, resolved at T0+3600s (1 hour)
        incidents = [
            _make_incident(
                "INC-MTTR-001",
                severity="Crítica",
                created_at="2026-12-01T10:00:00+00:00",
            ),
            _make_incident(
                "INC-MTTR-002",
                severity="Crítica",
                created_at="2026-12-01T12:00:00+00:00",
            ),
        ]
        events = [
            _make_resolution_event("INC-MTTR-001", occurred_at="2026-12-01T11:00:00+00:00"),
            _make_resolution_event("INC-MTTR-002", occurred_at="2026-12-01T13:00:00+00:00"),
        ]

        detail, summary = _compute_kpis_pure(incidents, events)

        # Both resolved: 3600s and 3600s
        crit_summary = [r for r in summary if r["severity"] == "Crítica"]
        self.assertEqual(len(crit_summary), 1)
        self.assertEqual(crit_summary[0]["avg_mttr_seconds"], 3600)

        # Also verify detail rows have correct mttr_seconds
        for d in detail:
            self.assertEqual(d["mttr_seconds"], 3600)

    # ----------------------------------------------------------------
    # KPI: Tasa de cumplimiento de SLA
    # company-BRIEFING.md: COUNT(MTTR < umbral) / COUNT(*) por severidad
    # SLA thresholds: Crítica < 72h (259200s), Alta < 7d (604800s)
    # ----------------------------------------------------------------
    def test_sla_compliance_rate_kpi(self) -> None:
        """KPI 'Tasa de cumplimiento SLA': must correctly classify SLA compliance.

        From company-BRIEFING.md:
        - Crítica SLA: 72 hours (259200s)
        - Alta SLA: 7 days (604800s)

        This test uses INC-CRIT-001 (resolved in 3d=259200s -> within 72h SLA)
        and INC-ALTA-001 (resolved in 7d=604800s -> within 7d SLA).
        """
        # INC-CRIT-001: created 2026-12-16T10:00, resolved 2026-12-19T10:00 = 3 days exactly
        # INC-ALTA-001: created 2026-12-10T10:00, resolved 2026-12-17T10:00 = 7 days exactly
        incidents = [
            _make_incident(
                "INC-SLA-001", severity="Crítica",
                created_at="2026-12-16T10:00:00+00:00",
            ),
            _make_incident(
                "INC-SLA-002", severity="Alta",
                created_at="2026-12-10T10:00:00+00:00",
            ),
        ]
        events = [
            _make_resolution_event("INC-SLA-001", occurred_at="2026-12-19T10:00:00+00:00"),
            _make_resolution_event("INC-SLA-002", occurred_at="2026-12-17T10:00:00+00:00"),
        ]

        detail, summary = _compute_kpis_pure(incidents, events)

        # Check detail-level SLA compliance
        detail_map = {d["incident_id"]: d for d in detail}
        self.assertEqual(
            detail_map["INC-SLA-001"]["sla_compliant"], 1,
            "Crítica resolved in 3d should be within 72h SLA",
        )
        self.assertEqual(
            detail_map["INC-SLA-002"]["sla_compliant"], 1,
            "Alta resolved in 7d should be within 7d SLA",
        )

        # Verify threshold constants per BRIEFING
        self.assertEqual(SLA_THRESHOLDS["Crítica"], 259200)
        self.assertEqual(SLA_THRESHOLDS["Alta"], 604800)

    # ----------------------------------------------------------------
    # Test defensivo: input inválido (campo nulo donde no se espera)
    # company-BRIEFING.md §Constraints: robustez ante datos malformados
    # ----------------------------------------------------------------
    def test_defensive_behavior_null_severity(self) -> None:
        """Comportamiento defensivo: incidente sin severidad debe usar valor por defecto."""
        incidents = [
            {
                # Missing 'severity' key entirely
                "incident_id": "INC-NULL-001",
                "title": "Sin severidad",
                "incident_type": "Sistemas y accesos",
                "country": "Estados Unidos",
                "channel": "Web",
                "responsible_area": "Tecnología",
                "status": "Abierto",
                "created_at": "2026-12-01T08:00:00+00:00",
                "updated_at": "2026-12-02T10:00:00+00:00",
            }
        ]
        detail, summary = _compute_kpis_pure(incidents, [])

        self.assertEqual(len(detail), 1)
        # compute_kpis defaults to "Media" when severity is missing
        self.assertEqual(detail[0]["severity"], "Media")
        self.assertIsNone(detail[0]["mttr_seconds"])

        # Summary should classify under "Media"
        media_summary = [r for r in summary if r["severity"] == "Media"]
        self.assertEqual(len(media_summary), 1)
        self.assertEqual(media_summary[0]["total_incidents"], 1)

    # ----------------------------------------------------------------
    # Validación de KPI calculado a mano contra definición del BRIEFING
    # company-BRIEFING.md: cálculo manual para input conocido
    # ----------------------------------------------------------------
    def test_manual_kpi_verification(self) -> None:
        """Validación manual: KPI 'Tasa de reincidencia' calculado a mano.

        Definición BRIEFING: Tasa de reincidencia = COUNT(reopened) / COUNT(*)

        Input conocido:
        - 4 incidentes: 2 reabiertos, 2 no reabiertos
        - Tasa esperada: 2/4 = 0.5
        """
        incidents = [
            _make_incident("INC-RE-001", severity="Media", status="Resuelto"),
            _make_incident("INC-RE-002", severity="Media", status="Resuelto"),
            _make_incident("INC-RE-003", severity="Media", status="Resuelto"),
            _make_incident("INC-RE-004", severity="Media", status="Resuelto"),
        ]
        events = [
            {"incident_id": "INC-RE-001", "event_type": "reopened", "occurred_at": "2026-12-02T10:00:00+00:00"},
            {"incident_id": "INC-RE-002", "event_type": "reopened", "occurred_at": "2026-12-02T11:00:00+00:00"},
            # INC-RE-003 and INC-RE-004 are not reopened
            _make_resolution_event("INC-RE-001"),
            _make_resolution_event("INC-RE-002"),
            _make_resolution_event("INC-RE-003"),
            _make_resolution_event("INC-RE-004"),
        ]

        detail, summary = _compute_kpis_pure(incidents, events)

        # Summary: calculate reopened_rate manually
        # total_incidents=4, reopened_incidents=2 => rate=0.5
        media = [r for r in summary if r["severity"] == "Media"]
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["total_incidents"], 4)
        self.assertEqual(media[0]["reopened_incidents"], 2)

        # Verify is_reopened flag on detail rows
        reopened_ids = {d["incident_id"] for d in detail if d["is_reopened"]}
        self.assertIn("INC-RE-001", reopened_ids)
        self.assertIn("INC-RE-002", reopened_ids)
        self.assertNotIn("INC-RE-003", reopened_ids)
        self.assertNotIn("INC-RE-004", reopened_ids)

    # ----------------------------------------------------------------
    # Test defensivo: incident_id faltante
    # ----------------------------------------------------------------
    def test_defensive_behavior_empty_incidents(self) -> None:
        """Comportamiento defensivo: lista vacía de incidentes."""
        detail, summary = _compute_kpis_pure([], [])
        self.assertEqual(len(detail), 0)
        self.assertEqual(len(summary), 0)

    # ----------------------------------------------------------------
    # Test: KPI 'Incidencias críticas abiertas'
    # company-BRIEFING.md: COUNT(*) WHERE severity='Crítica' AND status NOT IN ('Resuelto','Cerrado')
    # ----------------------------------------------------------------
    def test_critical_open_kpi(self) -> None:
        """KPI 'Incidencias críticas abiertas': must only count non-resolved criticals."""
        incidents = [
            _make_incident("INC-CRIT-OPEN-001", severity="Crítica", status="Abierto"),
            _make_incident("INC-CRIT-OPEN-002", severity="Crítica", status="Resuelto"),
            _make_incident("INC-CRIT-OPEN-003", severity="Crítica", status="Abierto"),
            _make_incident("INC-ALTA-001", severity="Alta", status="Abierto"),
        ]
        events = [
            _make_resolution_event("INC-CRIT-OPEN-002"),
        ]

        detail, summary = _compute_kpis_pure(incidents, events)

        crit_summary = [r for r in summary if r["severity"] == "Crítica"]
        self.assertEqual(len(crit_summary), 1)
        self.assertEqual(
            crit_summary[0]["critical_open"], 2,
            "2 críticas abiertas (INC-CRIT-OPEN-001 e INC-CRIT-OPEN-003)",
        )


if __name__ == "__main__":
    unittest.main()