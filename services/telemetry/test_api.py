"""Tests for the telemetry ingestion stub."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from services.telemetry.api import (
    SupabaseTelemetryStore,
    TelemetryService,
    create_app,
)


class FakeStore:
    def __init__(self) -> None:
        self.batches = []
        self.error = None

    def insert_many(self, rows):
        if self.error:
            raise self.error
        self.batches.append(rows)


class TelemetryAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = FakeStore()
        self.service = TelemetryService(store=self.store)
        self.client = TestClient(create_app(self.service))

    def valid_event(self, event_id="evt-001"):
        return {
            "eventId": event_id,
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

    def test_valid_batch_is_persisted_with_one_bulk_insert(self) -> None:
        response = self.client.post(
            "/telemetry/events",
            json={"events": [self.valid_event("evt-001"), self.valid_event("evt-002")]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"received": 2, "stored": 2, "rejected": 0})
        self.assertEqual(len(self.store.batches), 1)
        self.assertEqual(len(self.store.batches[0]), 2)
        self.assertEqual(self.store.batches[0][0]["event_id"], "evt-001")
        self.assertEqual(self.store.batches[0][0]["event_type"], "stock_threshold_triggered")
        self.assertEqual(
            json.loads(self.store.batches[0][0]["tags"]),
            self.valid_event()["properties"],
        )
        self.assertTrue(self.store.batches[0][0]["timestamp"].endswith("+00:00"))

    def test_mixed_batch_persists_valid_event_and_counts_invalid_events(self) -> None:
        extra_property = self.valid_event("evt-invalid-property")
        extra_property["properties"]["patient_name"] = "not permitted"
        missing_required = self.valid_event("evt-missing-property")
        del missing_required["properties"]["reorder_point"]
        invalid_type = self.valid_event("evt-invalid-type")
        invalid_type["event_type"] = "patient_record_viewed"

        response = self.client.post(
            "/telemetry/events",
            json={"events":[self.valid_event("evt-valid"), extra_property, missing_required, invalid_type]},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"received": 4, "stored": 1, "rejected": 3})
        self.assertEqual(len(self.store.batches), 1)
        self.assertEqual([row["event_id"] for row in self.store.batches[0]], ["evt-valid"])

    def test_invalid_only_batch_does_not_call_store(self) -> None:
        invalid = self.valid_event()
        del invalid["properties"]["reorder_point"]
        response = self.client.post("/telemetry/events", json={"events":[invalid]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"received": 1, "stored": 0, "rejected": 1})
        self.assertEqual(self.store.batches, [])

    def test_invalid_batch_shape_is_rejected(self) -> None:
        response = self.client.post("/telemetry/events", json={"events": "not-a-list"})
        self.assertEqual(response.status_code, 422)

    def test_supabase_store_posts_one_bulk_payload(self) -> None:
        with patch.dict("os.environ", {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "test-secret",
        }):
            store = SupabaseTelemetryStore()
        response = type("Response", (), {"status": 201, "__enter__": lambda self: self, "__exit__": lambda *args: None})()
        with patch("services.telemetry.api.urlopen", return_value=response) as urlopen_mock:
            store.insert_many([{"event_id":"evt-1"}, {"event_id":"evt-2"}])
        request = urlopen_mock.call_args[0][0]
        self.assertEqual(request.full_url, "https://example.supabase.co/rest/v1/telemetry_events")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Prefer"), "return=minimal")
        self.assertEqual(request.data, b'[{"event_id":"evt-1"},{"event_id":"evt-2"}]')

    def test_storage_failure_is_reported_as_service_unavailable(self) -> None:
        self.store.error = RuntimeError("connection failure")
        response = self.client.post("/telemetry/events", json={"events":[self.valid_event()]})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "Telemetry storage unavailable")


if __name__ == "__main__":
    unittest.main()
