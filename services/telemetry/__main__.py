"""Run the HealthCore telemetry endpoint locally."""

from __future__ import annotations

import os

import uvicorn

from services.telemetry.api import (
    LocalTelemetryStore,
    SupabaseTelemetryStore,
    TelemetryService,
    create_app,
)


def main() -> None:
    host = os.environ.get("TELEMETRY_HOST", "127.0.0.1")
    port = int(os.environ.get("TELEMETRY_PORT", "8000"))
    catalog_path = os.environ.get("TELEMETRY_CATALOG")
    telemetry_endpoint = os.environ.get(
        "TELEMETRY_ENDPOINT",
        "http://localhost:8000/telemetry/events",
    )
    database_path = os.environ.get("TELEMETRY_DATABASE", "telemetry.sqlite3")

    # Use Supabase store if both URL and key are configured, otherwise SQLite
    supabase_url = os.environ.get("SUPABASE_URL", "").strip()
    supabase_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if supabase_url and supabase_key:
        store = SupabaseTelemetryStore()
    else:
        store = LocalTelemetryStore(database_path=database_path)

    os.environ.setdefault("TELEMETRY_ENDPOINT", telemetry_endpoint)
    app = create_app(TelemetryService(catalog_path, store=store))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
