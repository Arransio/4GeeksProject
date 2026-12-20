"""FastAPI telemetry ingestion with real endpoint and append-only storage."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request as URLRequest, urlopen

from fastapi import APIRouter, Body, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Extra, ValidationError, validator


class TelemetryEvent(BaseModel):
    eventId: str
    timestamp: datetime
    sessionId: str
    userId: str
    event_type: str
    schemaVersion: str
    requestId: str
    properties: Dict[str, object]

    class Config:
        extra = Extra.forbid

    @validator("eventId", "sessionId", "userId", "requestId")
    def identifiers_must_be_opaque(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Identifier is required")
        return value.strip()


LOGGER = logging.getLogger("healthcore.telemetry")


class TelemetryService:
    """Validate telemetry envelopes and persist accepted events in Supabase."""

    def __init__(self, catalog_path: Optional[str] = None, store: Any = None) -> None:
        self.telemetry_endpoint = os.environ.get(
            "TELEMETRY_ENDPOINT",
            "http://localhost:8000/telemetry/events",
        )
        if catalog_path is None:
            catalog_path = str(
                Path(__file__).resolve().parents[2]
                / "docs/telemetry/event-schemas.json"
            )
        catalog = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
        self.events = {
            item["event_type"]: item
            for item in catalog.get("canonicalEventSchemas", [])
        }
        self.store = store if store is not None else SupabaseTelemetryStore()

    def validate(self, event: TelemetryEvent) -> dict:
        if event.schemaVersion != "1.0":
            raise HTTPException(status_code=400, detail="Unsupported schemaVersion")
        schema = self.events.get(event.event_type)
        if schema is None:
            raise HTTPException(status_code=400, detail="Unsupported event_type")
        allowed = set(schema["allowlist"])
        unexpected = set(event.properties) - allowed
        if unexpected:
            raise ValueError("Properties outside event allowlist")
        missing = {
            name
            for name, spec in schema["properties"].items()
            if spec.get("required") is True and name not in event.properties
        }
        if missing:
            raise ValueError("Required event properties are missing")
        payload_schema = schema.get("jsonSchema", {})
        for name, value in event.properties.items():
            property_schema = payload_schema.get("properties", {}).get(name, {})
            if not self._matches_schema(value, property_schema):
                raise ValueError("Event property does not match its schema")
        return event.dict()

    @classmethod
    def _matches_schema(cls, value: Any, schema: Dict[str, Any]) -> bool:
        expected = schema.get("type")
        if expected is not None:
            expected_types = expected if isinstance(expected, list) else [expected]
            if not any(cls._matches_type(value, item) for item in expected_types):
                return False
        if "enum" in schema and value not in schema["enum"]:
            return False
        if "const" in schema and value != schema["const"]:
            return False
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in schema and value < schema["minimum"]:
                return False
            if "maximum" in schema and value > schema["maximum"]:
                return False
        if isinstance(value, str) and "maxLength" in schema:
            if len(value) > schema["maxLength"]:
                return False
        if isinstance(value, list) and "items" in schema:
            item_schema = schema["items"]
            if isinstance(item_schema, str):
                item_schema = {"type": item_schema}
            if not all(cls._matches_schema(item, item_schema) for item in value):
                return False
        return True

    @staticmethod
    def _matches_type(value: Any, expected: str) -> bool:
        if expected == "null":
            return value is None
        if expected == "string":
            return isinstance(value, str)
        if expected == "integer":
            return type(value) is int
        if expected == "number":
            return type(value) in (int, float)
        if expected == "boolean":
            return isinstance(value, bool)
        if expected == "array":
            return isinstance(value, list)
        if expected == "object":
            return isinstance(value, dict)
        return False

    def insert_many(self, rows: List[Dict[str, Any]]) -> None:
        self.store.insert_many(rows)


class LocalTelemetryStore:
    """Append-only SQLite store mirroring the Supabase table schema for local dev.

    Uses the exact same schema as the Supabase migration:
      supabase/migrations/202612190001_create_telemetry_events.sql
    with an immutable trigger that rejects UPDATE and DELETE.
    """

    def __init__(self, database_path: str = "telemetry.sqlite3") -> None:
        self._connection = sqlite3.connect(database_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._create_schema()

    def _create_schema(self) -> None:
        with self._lock:
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS telemetry_events ("
                "  event_id TEXT PRIMARY KEY,"
                "  timestamp TEXT NOT NULL,"
                "  session_id TEXT NOT NULL,"
                "  user_id TEXT NOT NULL,"
                "  event_type TEXT NOT NULL,"
                "  schema_version TEXT NOT NULL,"
                "  request_id TEXT NOT NULL,"
                "  tags TEXT NOT NULL DEFAULT '{}'"
                ")"
            )
            indexes = [
                r["name"]
                for r in self._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            ]
            if "idx_telemetry_ts" not in indexes:
                self._connection.execute(
                    "CREATE INDEX idx_telemetry_ts ON telemetry_events (timestamp)"
                )
            if "idx_telemetry_evtype" not in indexes:
                self._connection.execute(
                    "CREATE INDEX idx_telemetry_evtype ON telemetry_events (event_type)"
                )
            triggers = [
                r["name"]
                for r in self._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger'"
                ).fetchall()
            ]
            if "no_update_on_telemetry" not in triggers:
                self._connection.execute(
                    "CREATE TRIGGER no_update_on_telemetry "
                    "BEFORE UPDATE ON telemetry_events "
                    "BEGIN "
                    "SELECT RAISE(ABORT, 'telemetry_events is append-only'); "
                    "END"
                )
            if "no_delete_on_telemetry" not in triggers:
                self._connection.execute(
                    "CREATE TRIGGER no_delete_on_telemetry "
                    "BEFORE DELETE ON telemetry_events "
                    "BEGIN "
                    "SELECT RAISE(ABORT, 'telemetry_events is append-only'); "
                    "END"
                )
            self._connection.commit()

    def insert_many(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        with self._lock:
            self._connection.executemany(
                """INSERT INTO telemetry_events
                   (event_id, timestamp, session_id, user_id, event_type,
                    schema_version, request_id, tags)
                   VALUES (:event_id, :timestamp, :session_id, :user_id,
                           :event_type, :schema_version, :request_id, :tags)""",
                rows,
            )
            self._connection.commit()

    def query_all(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM telemetry_events ORDER BY timestamp"
            ).fetchall()
            return [dict(row) for row in rows]

    def close(self) -> None:
        self._connection.close()


class SupabaseTelemetryStore:
    """Append-only bulk writer using Supabase's PostgREST endpoint."""

    def __init__(self) -> None:
        self.url = os.environ.get("SUPABASE_URL", "").rstrip("/")
        self.service_role_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")

    def insert_many(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        if not self.url or not self.service_role_key:
            raise RuntimeError("Supabase storage is not configured")
        request = URLRequest(
            self.url + "/rest/v1/telemetry_events",
            data=json.dumps(rows, separators=(",", ":")).encode("utf-8"),
            headers={
                "apikey": self.service_role_key,
                "Authorization": "Bearer " + self.service_role_key,
                "Content-Type": "application/json",
                "Prefer": "return=minimal",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=10) as response:
                if response.status not in (200, 201, 204):
                    raise RuntimeError("Supabase bulk insert failed")
        except (HTTPError, URLError, TimeoutError) as error:
            raise RuntimeError("Supabase bulk insert failed") from error


def create_telemetry_router(service: TelemetryService) -> APIRouter:
    router = APIRouter()

    @router.get("/health")
    def health() -> dict:
        return {"status": "ok", "accepted_event_types": len(service.events)}

    @router.post("/telemetry/events", status_code=200)
    def ingest(payload: Dict[str, Any] = Body(...)) -> dict:
        raw_events = payload.get("events") if isinstance(payload, dict) else None
        if not isinstance(raw_events, list):
            raise HTTPException(status_code=422, detail="Body must contain an events array")

        rows = []
        accepted_event_types = []
        rejected = 0
        model_validate = getattr(TelemetryEvent, "model_validate", None)
        for raw_event in raw_events:
            try:
                event = model_validate(raw_event) if model_validate else TelemetryEvent.parse_obj(raw_event)
                accepted = service.validate(event)
                rows.append({
                    "event_id": accepted["eventId"],
                    "timestamp": accepted["timestamp"].isoformat(),
                    "session_id": accepted["sessionId"],
                    "user_id": accepted["userId"],
                    "event_type": accepted["event_type"],
                    "schema_version": accepted["schemaVersion"],
                    "request_id": accepted["requestId"],
                    "tags": json.dumps(accepted["properties"], separators=(",", ":")),
                })
                accepted_event_types.append(event.event_type)
            except (ValidationError, HTTPException, ValueError, TypeError):
                rejected += 1

        safe_event_types = [
            event_type if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", event_type) else "invalid"
            for event_type in accepted_event_types
        ]
        LOGGER.info(
            "Received telemetry batch: count=%d event_types=%s",
            len(raw_events),
            ",".join(safe_event_types),
        )
        if rows:
            try:
                service.insert_many(rows)
            except RuntimeError as error:
                LOGGER.error("Telemetry bulk insert failed")
                raise HTTPException(status_code=503, detail="Telemetry storage unavailable") from error
        return {"received": len(raw_events), "stored": len(rows), "rejected": rejected}

    return router


def create_app(service: TelemetryService) -> FastAPI:
    app = FastAPI(title="HealthCore Telemetry Stub", version="1.0.0")
    app.state.telemetry_service = service

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:8766",
            "http://127.0.0.1:8766",
            "http://localhost:8765",
            "http://127.0.0.1:8765",
        ],
        allow_methods=["POST", "OPTIONS", "GET"],
        allow_headers=["Content-Type", "Accept"],
        allow_credentials=True,
    )

    app.include_router(create_telemetry_router(service))

    return app
