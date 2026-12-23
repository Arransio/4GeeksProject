#!/usr/bin/env python3
"""Nightly export script — ejecución nocturna programada (23:00 UTC).

Máquina de estados (vía job_runs):
    pending -> processing -> completed
                        -> failed

Flujo:
1. Determina target_date (TARGET_DATE env o ayer UTC).
2. Crea registro 'pending' en job_runs.
3. Lock: si ya hay un registro 'processing', aborta silenciosamente.
4. Idempotencia: si ya hay un registro 'completed', omite (log + exit).
5. Transiciona a 'processing'.
6. Exporta telemetry_events a CSV en data/raw/ (solo si el archivo no existe).
7. Lanza el pipeline como subproceso.
8. Transiciona a 'completed' o 'failed'.

Uso:
    python scripts/nightly_export.py                          # ayer UTC
    TARGET_DATE=2026-12-19 python scripts/nightly_export.py   # fecha arbitraria
"""

from __future__ import annotations

import csv
import logging
import os
import subprocess
import sys
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from typing import List

# ---------------------------------------------------------------------------
# Add project root to sys.path (needed when run as `python scripts/nightly_export.py`)
# ---------------------------------------------------------------------------

_project_root = Path(__file__).resolve().parents[1]
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))

from services.job_runner import (
    create_job_run,
    start_processing,
    complete_job,
    has_processing_lock,
    has_completed_for_date,
)
from data.pipelines.pipeline import (
    DEFAULT_PIPELINE_DB,
    _get_connection,
    _connection_locks,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

JOB_NAME = "nightly_export"
PIPELINE_ENTRY_POINT = [sys.executable, "-m", "data.pipelines.pipeline"]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-5s  %(name)s  %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S%z",
)
LOGGER = logging.getLogger("healthcore.nightly_export")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_target_date() -> date:
    """Resolve target_date from TARGET_DATE env or default to yesterday UTC."""
    raw = os.environ.get("TARGET_DATE")
    if raw:
        try:
            d = date.fromisoformat(raw)
            LOGGER.info("target_date resolved from TARGET_DATE env: %s", d.isoformat())
            return d
        except ValueError:
            LOGGER.error("Invalid TARGET_DATE format: %s (expected YYYY-MM-DD)", raw)
            sys.exit(1)
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    LOGGER.info("target_date defaulted to yesterday UTC: %s", yesterday.isoformat())
    return yesterday


def _csv_path(target_date: date) -> Path:
    """Return the expected CSV path for the given date."""
    return _project_root / "data" / "raw" / f"telemetry_{target_date.isoformat()}.csv"


def _export_telemetry_to_csv(target_date: date, csv_file: Path) -> int:
    """Export telemetry_events rows for target_date to a CSV file.

    Returns the number of rows exported.
    Only exports if the file does not already exist (idempotent).
    """
    if csv_file.exists():
        LOGGER.info(
            "CSV already exists, skipping export: %s",
            csv_file.name,
        )
        # Count existing rows
        with open(csv_file, "r", newline="") as f:
            return sum(1 for _ in f) - 1  # subtract header

    db_path = _project_root / "telemetry.sqlite3"
    if not db_path.exists():
        LOGGER.warning("Telemetry DB not found at %s, exporting 0 rows", db_path)
        csv_file.parent.mkdir(parents=True, exist_ok=True)
        with open(csv_file, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                "event_id", "timestamp", "session_id", "user_id",
                "event_type", "schema_version", "request_id", "tags",
            ])
        return 0

    conn = _get_connection(str(db_path))
    date_str = target_date.isoformat()
    with _connection_locks[str(db_path)]:
        rows = conn.execute(
            """SELECT event_id, timestamp, session_id, user_id,
                      event_type, schema_version, request_id, tags
               FROM telemetry_events
               WHERE date(timestamp) = :dt
               ORDER BY timestamp""",
            {"dt": date_str},
        ).fetchall()

    csv_file.parent.mkdir(parents=True, exist_ok=True)
    with open(csv_file, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "event_id", "timestamp", "session_id", "user_id",
            "event_type", "schema_version", "request_id", "tags",
        ])
        for row in rows:
            writer.writerow(row)

    count = len(rows)
    LOGGER.info("Exported %d telemetry rows to %s", count, csv_file.name)
    return count


def _run_pipeline() -> None:
    """Launch the incident executive pipeline as a subprocess.

    This is a separate process — it writes to pipeline_runs during its
    own execution. The nightly_export script does NOT wait for completion;
    it records that the pipeline was launched.
    """
    LOGGER.info("Launching pipeline subprocess: %s", " ".join(PIPELINE_ENTRY_POINT))
    result = subprocess.run(
        PIPELINE_ENTRY_POINT,
        cwd=str(_project_root),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Pipeline subprocess failed (exit code {result.returncode}): "
            f"stderr={result.stderr[:500]}"
        )
    LOGGER.info("Pipeline subprocess completed successfully")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    """Ejecución nocturna: export CSV + lanzar pipeline."""
    LOGGER.info("=== nightly_export started ===")

    # 1. Resolve target date
    target_date = _resolve_target_date()
    date_str = target_date.isoformat()

    # 2. Create pending record
    run_id = create_job_run(JOB_NAME, target_date)
    LOGGER.info("Created job_run id=%s target_date=%s status=pending", run_id, date_str)

    # 3. Distributed lock check: if another instance is processing, abort
    if has_processing_lock(JOB_NAME, target_date):
        LOGGER.info(
            "job=%s target_date=%s run_id=%s status=cancelled reason=processing_lock_exists",
            JOB_NAME, date_str, run_id,
        )
        # Mark this pending run as cancelled
        complete_job(
            run_id, JOB_NAME, target_date,
            error_message="cancelled: another instance is processing",
        )
        sys.exit(0)

    # 4. Idempotency check: if already completed for this date, skip
    if has_completed_for_date(JOB_NAME, target_date):
        LOGGER.info(
            "job=%s target_date=%s run_id=%s status=skipped reason=already_completed",
            JOB_NAME, date_str, run_id,
        )
        complete_job(
            run_id, JOB_NAME, target_date,
            error_message="skipped: already completed for this date",
        )
        sys.exit(0)

    # 5. Transition to processing
    start_processing(run_id, JOB_NAME, target_date)

    # 6. Execute export + pipeline with error handling
    error_message: str | None = None
    try:
        # 6a. Export telemetry to CSV
        csv_file = _csv_path(target_date)
        exported = _export_telemetry_to_csv(target_date, csv_file)
        LOGGER.info(
            "job=%s target_date=%s csv=%s rows_exported=%d",
            JOB_NAME, date_str, csv_file.name, exported,
        )

        # 6b. Launch the pipeline as a subprocess
        _run_pipeline()

    except Exception as exc:
        error_message = f"{type(exc).__name__}: {exc}"
        LOGGER.error(
            "job=%s target_date=%s run_id=%s status=failed error=%s",
            JOB_NAME, date_str, run_id, error_message,
        )
        # 7. Transition to failed (never leave in processing)
        complete_job(run_id, JOB_NAME, target_date, error_message=error_message)
        LOGGER.info("=== nightly_export failed ===")
        sys.exit(1)

    # 8. Transition to completed
    complete_job(run_id, JOB_NAME, target_date)
    LOGGER.info("=== nightly_export completed ===")


if __name__ == "__main__":
    main()