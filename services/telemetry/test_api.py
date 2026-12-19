"""Tests for the telemetry ingestion stub."""

from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from services.telemetry.api import TelemetryService, create_app


class TelemetryAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(create_app(TelemetryService()))

    def valid_event(self):
        return {
            "eventId": "evt-001",
            "timestamp": "2026-12-18T12:00:00Z",
            "sessionId": "ses-opq-001",
            "userId": "usr-opq-001",
            "event_type": "stock_threshold_triggered",
            "schemaVersion": "1.0",
            "requestId": "req-001",
            "properties": {
                "product_id": "P-1",
                "stock": 2,
                "reorder_point": 3,
            },
        }

    def test_health_and_catalog_loading(self) -> None:
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertGreater(health.json()["accepted_event_types"], 0)

    def test_accepts_allowlisted_event_batch(self) -> None:
        response = self.client.post(
            "/telemetry/events",
            json={"events": [self.valid_event(), self.valid_event()]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"received": 2})

    def test_rejects_property_outside_allowlist(self) -> None:
        payload = self.valid_event()
        payload["properties"]["patient_name"] = "not permitted"
        response = self.client.post("/telemetry/events", json={"events": [payload]})
        self.assertEqual(response.status_code, 400)

    def test_rejects_missing_required_property(self) -> None:
        payload = self.valid_event()
        del payload["properties"]["reorder_point"]
        response = self.client.post("/telemetry/events", json={"events": [payload]})
        self.assertEqual(response.status_code, 400)

    def test_rejects_unknown_event_type(self) -> None:
        payload = self.valid_event()
        payload["event_type"] = "patient_record_viewed"
        response = self.client.post("/telemetry/events", json={"events": [payload]})
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
