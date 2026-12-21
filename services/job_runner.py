"""Job runner — control de ejecuciones de procesos en segundo plano.

Proporciona funciones para crear, actualizar y consultar registros en la
tabla `job_runs`, que implementa la máquina de estados:

    pending -> processing -> completed
                        -> failed

El estado 'processing' actúa como distributed lock: una segunda instancia
del mismo job que encuentre un registro 'processing' aborta silenciosamente.

Uso (nightly_export.py, etc.):

    from services.job_runner import create_job_run, has_processing_lock, ...

    run_id = create_job_run("nightly_export", target_date)
    if has_processing_lock("nightly_export", target_date):
        logger.info("Ya hay una ejecución en curso, abortando")
        sys.exit(0)
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from data.pipelines.pipeline import (
    DEFAULT_PIPELINE_DB,
    _get_connection,
    _connection_locks,
    _ensure_pipeline_schema,
)

LOGGER = logging.getLogger("healthcore.job_runner")

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _query(sql: str, pipeline_db: str = DEFAULT_PIPELINE_DB, **params: Any) -> List[Dict[str, Any]]:
    """Execute a read query against job_runs in the pipeline DB."""
    conn = _get_connection(pipeline_db)
    with _connection_locks[pipeline_db]:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


def _execute(sql: str, pipeline_db: str = DEFAULT_PIPELINE_DB, **params: Any) -> None:
    """Execute a write statement against job_runs in the pipeline DB."""
    conn = _get_connection(pipeline_db)
    with _connection_locks[pipeline_db]:
        conn.execute(sql, params)
        conn.commit()


def _ensure_table(pipeline_db: str = DEFAULT_PIPELINE_DB) -> None:
    """Ensure job_runs table exists in the given pipeline DB."""
    _ensure_pipeline_schema(pipeline_db)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def create_job_run(
    job_name: str,
    target_date: date,
    pipeline_db: str = DEFAULT_PIPELINE_DB,
) -> int:
    """Create a new job_run record with status 'pending'.

    Returns the auto-generated id.
    """
    _ensure_table(pipeline_db)
    conn = _get_connection(pipeline_db)
    with _connection_locks[pipeline_db]:
        cursor = conn.execute(
            """INSERT INTO job_runs (job_name, target_date, status, started_at, created_at)
               VALUES (:job_name, :target_date, 'pending', datetime('now'), datetime('now'))""",
            {"job_name": job_name, "target_date": target_date.isoformat()},
        )
        conn.commit()
        run_id = cursor.lastrowid
    LOGGER.info(
        "job=%s target_date=%s run_id=%s status=pending",
        job_name, target_date.isoformat(), run_id,
    )
    return run_id


def start_processing(
    run_id: int,
    job_name: str,
    target_date: date,
    pipeline_db: str = DEFAULT_PIPELINE_DB,
) -> None:
    """Transition a job_run from 'pending' to 'processing'.

    Raises ValueError if the record is not in 'pending' state.
    """
    now = datetime.now(timezone.utc).isoformat()
    _execute(
        """UPDATE job_runs
           SET status = 'processing', started_at = :now
           WHERE id = :run_id AND status = 'pending'""",
        pipeline_db=pipeline_db,
        run_id=run_id,
        now=now,
    )
    LOGGER.info(
        "job=%s target_date=%s run_id=%s status=processing",
        job_name, target_date.isoformat(), run_id,
    )


def complete_job(
    run_id: int,
    job_name: str,
    target_date: date,
    error_message: Optional[str] = None,
    pipeline_db: str = DEFAULT_PIPELINE_DB,
) -> str:
    """Transition a job_run to 'completed' or 'failed'.

    Returns the final status.
    """
    status = "failed" if error_message else "completed"
    finished = datetime.now(timezone.utc).isoformat()
    _execute(
        """UPDATE job_runs
           SET status = :status, finished_at = :finished, error_message = :error
           WHERE id = :run_id""",
        pipeline_db=pipeline_db,
        run_id=run_id,
        status=status,
        finished=finished,
        error=error_message,
    )
    LOGGER.info(
        "job=%s target_date=%s run_id=%s status=%s error=%s",
        job_name, target_date.isoformat(), run_id, status, error_message or "",
    )
    return status


# ---------------------------------------------------------------------------
# Lock & idempotency queries
# ---------------------------------------------------------------------------


def has_processing_lock(
    job_name: str,
    target_date: date,
    pipeline_db: str = DEFAULT_PIPELINE_DB,
) -> bool:
    """Return True if there's already a 'processing' record for this job.

    This is the distributed lock: if another instance is running, abort.
    """
    rows = _query(
        "SELECT 1 FROM job_runs WHERE job_name = :job AND target_date = :dt AND status = 'processing' LIMIT 1",
        pipeline_db=pipeline_db,
        job=job_name,
        dt=target_date.isoformat(),
    )
    return len(rows) > 0


def has_completed_for_date(
    job_name: str,
    target_date: date,
    pipeline_db: str = DEFAULT_PIPELINE_DB,
) -> bool:
    """Return True if there's already a 'completed' record for (job, target_date).

    This provides idempotency: running the same job twice for the same date
    should not re-export or re-run the pipeline.
    """
    rows = _query(
        "SELECT 1 FROM job_runs WHERE job_name = :job AND target_date = :dt AND status = 'completed' LIMIT 1",
        pipeline_db=pipeline_db,
        job=job_name,
        dt=target_date.isoformat(),
    )
    return len(rows) > 0


def get_last_run(
    job_name: str,
    pipeline_db: str = DEFAULT_PIPELINE_DB,
) -> Optional[Dict[str, Any]]:
    """Return the most recent job_run for the given job_name, or None."""
    rows = _query(
        "SELECT * FROM job_runs WHERE job_name = :job ORDER BY id DESC LIMIT 1",
        pipeline_db=pipeline_db,
        job=job_name,
    )
    return rows[0] if rows else None