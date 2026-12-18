"""Run the HealthCore telemetry endpoint locally."""

from __future__ import annotations

import os

import uvicorn

from services.telemetry.api import TelemetryService, create_app


def main() -> None:
    host = os.environ.get("TELEMETRY_HOST", "127.0.0.1")
    port = int(os.environ.get("TELEMETRY_PORT", "8000"))
    catalog_path = os.environ.get("TELEMETRY_CATALOG")
    telemetry_endpoint = os.environ.get(
        "TELEMETRY_ENDPOINT",
        "http://localhost:8000/telemetry/events",
    )
    os.environ.setdefault("TELEMETRY_ENDPOINT", telemetry_endpoint)
    app = create_app(TelemetryService(catalog_path))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
