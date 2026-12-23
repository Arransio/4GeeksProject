#!/usr/bin/env python3
"""Entry point for the RFP Intake Service.

Usage:
    python3 -m services.rfp_intake

Starts uvicorn on the configured host/port (default: 0.0.0.0:8777).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Asegurar que el proyecto root está en sys.path para imports desde data.pipelines
project_root = Path(__file__).resolve().parents[2]
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("RFP_INTAKE_HOST", "0.0.0.0")
    port = int(os.environ.get("RFP_INTAKE_PORT", "8777"))

    uvicorn.run(
        "services.rfp_intake.api:create_rfp_intake_app",
        host=host,
        port=port,
        reload=True,
        factory=True,
    )