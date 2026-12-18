"""HTTP integration tests for the exact HealthCore incident API."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from services.incident_manager.api import create_app, load_catalogs
from services.incident_manager.service import IncidentService


class IncidentAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = TemporaryDirectory()
        catalogs = load_catalogs(Path(__file__).with_name("catalogs.json"))
        self.service = IncidentService(":memory:", catalogs)
        static_dir = Path(self.temporary_directory.name)
        (static_dir / "index.html").write_text("<main>Incident desk</main>", encoding="utf-8")
        self.app = create_app(self.service, static_dir)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.service.close()
        self.temporary_directory.cleanup()

    def create_incident(self):
        return self.client.post(
            "/api/incidents",
            json={
                "clinic_location": "UK-London-01",
                "country": "uk",
                "channel": "compliance_escalation",
                "type": "compliance_concern",
                "severity": "critical",
                "responsible_area": "compliance",
                "title": "Access review concern",
                "description": "A compliance access review requires a documented response.",
                "assigned_to": "Claire Whitfield",
                "patient_ref": "PAT-OPQ-200",
            },
            headers={"X-Actor": "operator@example.test"},
        )

    def test_create_filter_assignment_transition_history_and_summary(self) -> None:
        created = self.create_incident()
        self.assertEqual(created.status_code, 201)
        incident = created.json()
        self.assertEqual(incident["type"], "compliance_concern")
        self.assertEqual(incident["patient_ref"], "PAT-OPQ-200")

        listing = self.client.get(
            "/api/incidents", params={"severity": "critical", "status": "open", "country": "uk"}
        )
        self.assertEqual(len(listing.json()), 1)

        assigned = self.client.patch(
            f"/api/incidents/{incident['incident_id']}",
            json={"assigned_to": "James Osei"},
            headers={"X-Actor": "operations@example.test"},
        )
        self.assertEqual(assigned.status_code, 200)

        transitioned = self.client.patch(
            f"/api/incidents/{incident['incident_id']}",
            json={"status": "assigned"},
            headers={"X-Actor": "technology@example.test"},
        )
        self.assertEqual(transitioned.status_code, 200)

        history = self.client.get(f"/api/incidents/{incident['incident_id']}/history")
        event_types = [event["event_type"] for event in history.json()]
        self.assertIn("assignment_changed", event_types)
        self.assertIn("status_changed", event_types)

        summary = self.client.get("/api/summary/open-by-severity")
        self.assertEqual(summary.json(), {"critical": 1, "high": 0, "medium": 0, "low": 0})

    def test_invalid_catalog_and_phi_text_return_errors(self) -> None:
        missing_actor = self.client.post("/api/incidents", json={
            "country": "us", "channel": "dashboard", "type": "system_outage",
            "severity": "low", "responsible_area": "technology",
            "title": "Fixture", "description": "Fixture description",
        })
        self.assertEqual(missing_actor.status_code, 422)

        invalid = self.create_incident()
        incident_id = invalid.json()["incident_id"]
        rejected = self.client.patch(
            f"/api/incidents/{incident_id}",
            json={"description": "Patient John Doe, MRN 123"},
            headers={"X-Actor": "operator@example.test"},
        )
        self.assertEqual(rejected.status_code, 400)

    def test_catalog_route_and_static_backoffice(self) -> None:
        catalogs = self.client.get("/api/catalogs")
        payload = catalogs.json()
        self.assertEqual(payload["closed_statuses"], ["closed"])
        self.assertEqual(payload["initial_status"], "open")
        self.assertIn("compliance_concern", payload["types"])
        self.assertIn("reopened", payload["statuses"])

        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)


if __name__ == "__main__":
    unittest.main()