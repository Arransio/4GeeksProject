#!/usr/bin/env python3
"""Run the HealthCore Executive Reporting service locally."""

import os
import sys
from pathlib import Path

import uvicorn

# Ensure the project root is on the path for data.pipelines imports
project_root = Path(__file__).resolve().parents[2]
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from services.reporting.api import create_reporting_app


def main() -> None:
    host = os.environ.get("REPORTING_HOST", "127.0.0.1")
    port = int(os.environ.get("REPORTING_PORT", "8766"))

    app = create_reporting_app()
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()