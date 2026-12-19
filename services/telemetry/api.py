"""FastAPI telemetry ingestion stub and allowlist validator."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Extra, validator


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


class TelemetryBatch(BaseModel):
    events: List[TelemetryEvent]

    class Config:
        extra = Extra.forbid


LOGGER = logging.getLogger("healthcore.telemetry")


class TelemetryService:
    """Validate telemetry envelopes against the exported domain catalog."""

    def __init__(self, catalog_path: Optional[str] = None) -> None:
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

    def validate(self, event: TelemetryEvent) -> dict:
        if event.schemaVersion != "1.0":
            raise HTTPException(status_code=400, detail="Unsupported schemaVersion")
        schema = self.events.get(event.event_type)
        if schema is None:
            raise HTTPException(status_code=400, detail="Unsupported event_type")
        allowed = set(schema["allowlist"])
        unexpected = set(event.properties) - allowed
        if unexpected:
            raise HTTPException(
                status_code=400,
                detail="Properties outside allowlist: " + ", ".join(sorted(unexpected)),
            )
        missing = {
            name
            for name, spec in schema["properties"].items()
            if spec.get("required") is True and name not in event.properties
        }
        if missing:
            raise HTTPException(
                status_code=400,
                detail="Missing required properties: " + ", ".join(sorted(missing)),
            )
        return event.dict()


def create_telemetry_router(service: TelemetryService) -> APIRouter:
    router = APIRouter()

    @router.get("/health")
    def health() -> dict:
        return {"status": "ok", "accepted_event_types": len(service.events)}

    @router.post("/telemetry/events", status_code=200)
    def ingest(batch: TelemetryBatch) -> dict:
        accepted = []
        for event in batch.events:
            accepted.append(service.validate(event))
        event_types = [event.event_type for event in batch.events]
        LOGGER.info(
            "Received telemetry batch: count=%d event_types=%s",
            len(batch.events),
            ",".join(event_types),
        )
        return {"received": len(accepted)}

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
