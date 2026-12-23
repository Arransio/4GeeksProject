# HealthCore telemetry ingestion

Stub FastAPI service for the inventory telemetry contract.

## Run

```bash
PYTHONPATH=. python3 -m services.telemetry
```

The service listens on `http://127.0.0.1:8000` by default.

- `GET /health`
- `POST /telemetry/events` with body `{"events":[...]}` and response `{"received":N}`

Use `TELEMETRY_HOST`, `TELEMETRY_PORT`, and `TELEMETRY_CATALOG` to override defaults.

The endpoint validates the Event Envelope, `schemaVersion`, `event_type`, required properties, and property allowlists against `docs/telemetry/event-schemas.json`. It is a validation stub; it does not persist events yet.
