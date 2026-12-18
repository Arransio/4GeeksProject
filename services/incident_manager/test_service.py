"""Tests for the exact HealthCore incident catalogs, lifecycle, and audit history."""

import unittest
from pathlib import Path

from services.incident_manager.api import load_catalogs
from services.incident_manager.service import IncidentService, InvalidIncident


def approved_catalogs():
    return load_catalogs(Path(__file__).with_name("catalogs.json"))


class IncidentServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = IncidentService(":memory:", approved_catalogs())
        self.incident = self.service.create_incident(
            clinic_location="US-East-01",
            country="us",
            channel="phone",
            type="system_outage",
            severity="critical",
            responsible_area="technology",
            title="Central scheduling unavailable",
            description="The central scheduling service is unavailable across the network.",
            assigned_to="James Osei",
            patient_ref="PAT-OPQ-100",
            actor="operator@example.test",
        )

    def tearDown(self) -> None:
        self.service.close()

    def test_catalogs_and_initial_entity_are_exact(self) -> None:
        self.assertEqual(self.incident["status"], "open")
        self.assertEqual(self.incident["country"], "us")
        self.assertEqual(self.incident["patient_ref"], "PAT-OPQ-100")
        self.assertEqual(self.service.catalogs.types[0], "system_outage")
        self.assertIn("reopened", self.service.catalogs.statuses)

    def test_status_responsibility_assignment_and_field_changes_are_audited(self) -> None:
        incident_id = self.incident["incident_id"]
        self.service.assign_person(incident_id, assigned_to="Claire Whitfield", actor="ops@example.test")
        self.service.assign_incident(incident_id, responsible_area="compliance", actor="ops@example.test")
        self.service.transition_incident(incident_id, status="assigned", actor="ops@example.test")
        history = self.service.get_history(incident_id)
        event_types = [event["event_type"] for event in history]
        self.assertIn("assignment_changed", event_types)
        self.assertIn("responsibility_changed", event_types)
        self.assertIn("status_changed", event_types)

    def test_invalid_catalog_and_phi_text_are_rejected(self) -> None:
        with self.assertRaisesRegex(InvalidIncident, "Unsupported type"):
            self.service.update_incident(self.incident["incident_id"], type="billing", actor="operator")
        with self.assertRaisesRegex(InvalidIncident, "must not contain"):
            self.service.update_incident(
                self.incident["incident_id"],
                description="The patient record shows MRN 123",
                actor="operator",
            )

    def test_reopened_transition_is_visible_in_history(self) -> None:
        incident_id = self.incident["incident_id"]
        for status in ("assigned", "in_progress", "resolved", "reopened"):
            self.service.transition_incident(incident_id, status=status, actor="operator")
        history = self.service.get_history(incident_id)
        reopened = [event for event in history if event["new_value"] == "reopened"]
        self.assertEqual(len(reopened), 1)
        self.assertEqual(reopened[0]["old_value"], "resolved")

    def test_critical_requires_resolved_before_closed(self) -> None:
        incident_id = self.incident["incident_id"]
        for status in ("assigned", "in_progress"):
            self.service.transition_incident(incident_id, status=status, actor="operator")
        with self.assertRaisesRegex(InvalidIncident, "resolved before closed"):
            self.service.transition_incident(incident_id, status="closed", actor="operator")

    def test_filters_and_open_summary(self) -> None:
        self.assertEqual(len(self.service.list_incidents(status="open", severity="critical", country="us")), 1)
        self.assertEqual(self.service.open_incidents_by_severity(), {
            "critical": 1, "high": 0, "medium": 0, "low": 0,
        })

    def test_seed_dataset_has_required_coverage(self) -> None:
        seed_incidents = IncidentService(":memory:", approved_catalogs())
        self.assertEqual(seed_incidents.seed_incidents(), 12)
        incidents = seed_incidents.list_incidents()
        self.assertEqual(len({item["country"] for item in incidents}), 2)
        severities = {item["severity"] for item in incidents}
        self.assertEqual(severities, {"critical", "high", "medium", "low"})
        self.assertTrue(any(item["type"] == "compliance_concern" and item["severity"] == "critical" for item in incidents))
        self.assertTrue(any(item["patient_ref"] for item in incidents))
        reopened = [item for item in incidents if item["status"] == "reopened"]
        self.assertTrue(reopened)
        history = seed_incidents.get_history(reopened[0]["incident_id"])
        self.assertTrue(any(event["new_value"] == "reopened" for event in history))
        seed_incidents.close()


if __name__ == "__main__":
    unittest.main()