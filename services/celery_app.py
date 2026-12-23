"""Celery app for HealthCore background task orchestration.

Broker & result backend: Redis (configured via REDIS_URL env var).

Tasks:
    run_pipeline_async  — Encapsula incident_executive_pipeline como tarea Celery.
                         El endpoint POST /reporting/pipeline/trigger encola esta
                         tarea y devuelve 202 Accepted con el task_id.

Reintentos:
    max_retries=3 con backoff exponencial (countdown creciente).
    Tras agotar reintentos, la tarea se registra en la Dead Letter Queue (tabla
    task_dlq en pipeline.sqlite3).

Uso:
    worker:   celery -A services.celery_app worker --loglevel=info
    monitor:  flower -A services.celery_app --port=5555
"""

from __future__ import annotations

import json
import logging
import os
import time
import traceback
from datetime import datetime, timezone
from typing import Any, Dict, Optional

# Force ephemeral Prefect mode — no server needed in the worker either
if not os.environ.get("PREFECT_API_URL"):
    os.environ["PREFECT_API_URL"] = ""

from celery import Celery, Task
from celery.signals import task_failure, task_retry, task_success

from data.pipelines.pipeline import (
    DEFAULT_PIPELINE_DB,
    _get_connection,
    _connection_locks,
    incident_executive_pipeline,
    FLOW_NAME,
)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-5s  %(name)s  %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S%z",
)
LOGGER = logging.getLogger("healthcore.celery")

# ---------------------------------------------------------------------------
# Celery app
# ---------------------------------------------------------------------------

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

celery_app = Celery(
    "healthcore",
    broker=REDIS_URL,
    backend=REDIS_URL,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
)

# ---------------------------------------------------------------------------
# Dead Letter Queue helpers
# ---------------------------------------------------------------------------

DLQ_TABLE = "task_dlq"


def _ensure_dlq_table() -> None:
    """Create the DLQ table if it does not exist."""
    conn = _get_connection(DEFAULT_PIPELINE_DB)
    with _connection_locks[DEFAULT_PIPELINE_DB]:
        conn.execute(
            f"""CREATE TABLE IF NOT EXISTS {DLQ_TABLE} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                task_name TEXT NOT NULL,
                attempt INTEGER NOT NULL,
                error_message TEXT,
                traceback TEXT,
                timestamp TEXT NOT NULL
            )"""
        )
        conn.commit()


def _record_dlq(
    task_id: str,
    task_name: str,
    attempt: int,
    error_message: str,
    tb: Optional[str] = None,
) -> None:
    """Record a task failure in the Dead Letter Queue."""
    _ensure_dlq_table()
    conn = _get_connection(DEFAULT_PIPELINE_DB)
    now = datetime.now(timezone.utc).isoformat()
    with _connection_locks[DEFAULT_PIPELINE_DB]:
        conn.execute(
            f"""INSERT INTO {DLQ_TABLE}
                (task_id, task_name, attempt, error_message, traceback, timestamp)
                VALUES (?, ?, ?, ?, ?, ?)""",
            (task_id, task_name, attempt, error_message, tb, now),
        )
        conn.commit()
    LOGGER.error(
        "DLQ record task_id=%s task_name=%s attempt=%d error=%s",
        task_id, task_name, attempt, error_message,
    )


# ---------------------------------------------------------------------------
# Base task with retry + DLQ
# ---------------------------------------------------------------------------


class HealthCoreTask(Task):
    """Base task class with automatic retry (exponential backoff) and DLQ.

    - max_retries=3
    - countdown creciente: 10s, 30s, 90s
    - Tras el ultimo fallo, registra en DLQ y no reintenta mas.
    """

    autoretry_for = (Exception,)
    max_retries = 3
    retry_backoff = True
    retry_backoff_max = 90
    retry_jitter = True

    def on_retry(self, exc, task_id, args, kwargs, einfo):
        LOGGER.warning(
            "task=%s task_id=%s attempt=%d error=%s retrying...",
            self.name, task_id, self.request.retries, exc,
        )

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        LOGGER.error(
            "task=%s task_id=%s status=failure error=%s",
            self.name, task_id, exc,
        )
        # DLQ: registrar tras agotar reintentos
        attempt = self.request.retries + 1 if self.request.retries else 1
        _record_dlq(
            task_id=task_id,
            task_name=self.name,
            attempt=attempt,
            error_message=str(exc),
            tb=traceback.format_exc() if einfo else None,
        )


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


@celery_app.task(
    bind=True,
    base=HealthCoreTask,
    name="run_pipeline_async",
    max_retries=3,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=90,
    retry_jitter=True,
)
def run_pipeline_async(self: Task, triggered_by: str = "celery") -> Dict[str, Any]:
    """Execute the incident executive pipeline as a Celery task.

    Esta tarea se encola desde POST /reporting/pipeline/trigger.
    El payload en cola contiene solo identificadores (triggered_by),
    no datos volumosos.
    """
    task_id = self.request.id
    attempt = self.request.retries + 1 if self.request.retries else 1
    start = time.time()

    LOGGER.info(
        "task=%s task_id=%s attempt=%d status=started triggered_by=%s",
        "run_pipeline_async", task_id, attempt, triggered_by,
    )

    try:
        result = incident_executive_pipeline(triggered_by=triggered_by)

        duration = time.time() - start
        state = result.get("state", "Unknown")
        LOGGER.info(
            "task=%s task_id=%s attempt=%d status=%s duration=%.2fs run_id=%s",
            "run_pipeline_async", task_id, attempt, state, duration,
            result.get("run_id", "unknown"),
        )
        return result

    except Exception as exc:
        duration = time.time() - start
        LOGGER.error(
            "task=%s task_id=%s attempt=%d status=failure duration=%.2fs error=%s",
            "run_pipeline_async", task_id, attempt, duration, exc,
        )
        # Reintentar con backoff exponencial
        raise self.retry(exc=exc, countdown=min(10 * (2 ** self.request.retries), 90))


@celery_app.task(
    bind=True,
    base=HealthCoreTask,
    name="run_rfp_intake",
    max_retries=3,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=90,
    retry_jitter=True,
)
def run_rfp_intake(self: Task, ticket_id: str) -> Dict[str, Any]:
    """Execute the RFP Intake pipeline as a Celery task.

    Esta tarea se encola desde POST /rfp/upload y POST /rfp/tickets/{id}/reprocess.
    El payload contiene solo el ticket_id; la tarea resuelve el ticket desde el store.
    """
    task_id = self.request.id
    attempt = self.request.retries + 1 if self.request.retries else 1
    start = time.time()

    LOGGER.info(
        "task=%s task_id=%s attempt=%d status=started ticket_id=%s",
        "run_rfp_intake", task_id, attempt, ticket_id,
    )

    try:
        from services.rfp_intake.db import create_rfp_store
        from services.rfp_intake.models import Ticket
        from data.pipelines.rfp_intake.graph import run_rfp_pipeline

        store = create_rfp_store()
        ticket = store.get_ticket(ticket_id)

        if ticket is None:
            raise ValueError(f"Ticket {ticket_id} no encontrado")

        result = run_rfp_pipeline(
            ticket=ticket,
            pdf_path=ticket.raw_pdf_path,
            store=store,
            update_status=True,
        )

        duration = time.time() - start
        LOGGER.info(
            "task=%s task_id=%s attempt=%d status=completed ticket_id=%s "
            "status=%s duration=%.2fs",
            "run_rfp_intake", task_id, attempt, ticket_id,
            result.ticket.status, duration,
        )

        return {
            "ticket_id": ticket_id,
            "status": result.ticket.status,
            "duration_seconds": duration,
        }

    except Exception as exc:
        duration = time.time() - start
        LOGGER.error(
            "task=%s task_id=%s attempt=%d status=failure ticket_id=%s "
            "duration=%.2fs error=%s",
            "run_rfp_intake", task_id, attempt, ticket_id, duration, exc,
        )
        raise self.retry(exc=exc, countdown=min(10 * (2 ** self.request.retries), 90))


@celery_app.task(
    bind=True,
    base=HealthCoreTask,
    name="run_rfp_intake_part2",
    max_retries=3,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=90,
    retry_jitter=True,
)
def run_rfp_intake_part2(self: Task, ticket_id: str) -> Dict[str, Any]:
    """Execute the RFP Intake Part 2 (generation & evaluation) as a Celery task.

    Esta tarea se encola desde POST /rfp/tickets/{id}/generate.
    Consume el handoff de la Parte 1 (key_aspects) sin re-parsear el PDF.
    """
    task_id = self.request.id
    attempt = self.request.retries + 1 if self.request.retries else 1
    start = time.time()

    LOGGER.info(
        "task=%s task_id=%s attempt=%d status=started ticket_id=%s",
        "run_rfp_intake_part2", task_id, attempt, ticket_id,
    )

    try:
        from services.rfp_intake.db import create_rfp_store
        from data.pipelines.rfp_intake.graph_part2 import run_generation_pipeline

        store = create_rfp_store()
        ticket = store.get_ticket(ticket_id)

        if ticket is None:
            raise ValueError(f"Ticket {ticket_id} no encontrado")

        handoff = run_generation_pipeline(
            ticket_id=ticket_id,
            store=store,
            update_status=True,
        )

        final_ticket = store.get_ticket(ticket_id)
        duration = time.time() - start

        LOGGER.info(
            "task=%s task_id=%s attempt=%d status=completed ticket_id=%s "
            "needs_review=%s final_status=%s duration=%.2fs",
            "run_rfp_intake_part2", task_id, attempt, ticket_id,
            handoff.needs_human_review,
            final_ticket.status if final_ticket else "unknown",
            duration,
        )

        return {
            "ticket_id": ticket_id,
            "status": final_ticket.status if final_ticket else "unknown",
            "needs_human_review": handoff.needs_human_review,
            "duration_seconds": duration,
        }

    except Exception as exc:
        duration = time.time() - start
        LOGGER.error(
            "task=%s task_id=%s attempt=%d status=failure ticket_id=%s "
            "duration=%.2fs error=%s",
            "run_rfp_intake_part2", task_id, attempt, ticket_id, duration, exc,
        )
        raise self.retry(exc=exc, countdown=min(10 * (2 ** self.request.retries), 90))


# ── run_rfp_intake_part3 ──────────────────────────────────────────────────────


@celery_app.task(
    bind=True,
    base=HealthCoreTask,
    name="run_rfp_intake_part3",
    max_retries=3,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=90,
    retry_jitter=True,
)
def run_rfp_intake_part3(self: Task, ticket_id: str) -> Dict[str, Any]:
    """Ejecuta la Parte 3 del pipeline RFP Intake (aprobación humana).

    Crea solicitudes de aprobación para cada departamento y persiste
    el estado via checkpointer. El pipeline se queda en espera hasta
    que los aprobadores respondan via API.
    """
    task_id = self.request.id
    attempt = self.request.retries + 1 if self.request.retries else 1
    start = time.time()

    LOGGER.info(
        "task=%s task_id=%s attempt=%d status=started ticket_id=%s",
        "run_rfp_intake_part3", task_id, attempt, ticket_id,
    )

    try:
        from services.rfp_intake.db import create_rfp_store
        from data.pipelines.rfp_intake.graph_part3 import run_approval_pipeline

        store = create_rfp_store()
        state = run_approval_pipeline(ticket_id, store, update_status=True)

        duration = time.time() - start
        pending = sum(1 for s in state.department_status.values()
                      if s in ("pending", "awaiting_approval"))

        LOGGER.info(
            "task=%s task_id=%s attempt=%d status=success ticket_id=%s "
            "duration=%.2fs stage=%s pending=%d",
            "run_rfp_intake_part3", task_id, attempt, ticket_id,
            duration, state.current_stage, pending,
        )

        store.close()
        return {
            "ticket_id": ticket_id,
            "stage": state.current_stage,
            "pending_approvals": pending,
            "duration_seconds": duration,
        }
    except Exception as exc:
        duration = time.time() - start
        LOGGER.error(
            "task=%s task_id=%s attempt=%d status=failure ticket_id=%s "
            "duration=%.2fs error=%s",
            "run_rfp_intake_part3", task_id, attempt, ticket_id, duration, exc,
        )
        raise self.retry(exc=exc, countdown=min(10 * (2 ** self.request.retries), 90))


# ---------------------------------------------------------------------------
# Signals observability
# ---------------------------------------------------------------------------


@task_success.connect
def log_task_success(sender=None, task_id=None, **kwargs):
    LOGGER.info("task_id=%s status=success", task_id)


@task_failure.connect
def log_task_failure(sender=None, task_id=None, exception=None, **kwargs):
    LOGGER.error("task_id=%s status=failure error=%s", task_id, exception)


@task_retry.connect
def log_task_retry(sender=None, task_id=None, exception=None, **kwargs):
    LOGGER.warning("task_id=%s status=retry error=%s", task_id, exception)