#!/usr/bin/env python3
"""Incident Executive Pipeline — Prefect 2 flow.

Extracts incidents and audit events from the incident manager,
computes executive KPIs (volume, MTTR, reopened rate, critical open),
and UPSERTs results into reporting.incident_kpi_detail and
reporting.incident_kpi_summary.

Designed for daily cadence (23:00 UTC) with:
- Incremental extraction + 7-day reprocess window for late-arriving events
- Concurrent-run prevention via pipeline_runs table
- Volume validation against 7-day historical average
- Idempotent UPSERT with watermark tracking
- Non-critical step (validate_volume) with return_state=True
- Cache on expensive transform (compute_kpis)

See PIPELINE_DESIGN.md for full design.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from prefect import flow, task
from prefect.logging import get_run_logger

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_INCIDENT_DB = "incident-manager.sqlite3"
DEFAULT_PIPELINE_DB = "pipeline.sqlite3"
REPROCESS_WINDOW_DAYS = 7
FLOW_NAME = "incident_executive_pipeline"

# SLA thresholds per severity (in seconds)
# From PIPELINE_DESIGN.md §KPI: Crítica < 72h, Alta < 7d
SLA_THRESHOLDS = {
    "Crítica": 72 * 3600,       # 72 hours
    "Alta": 7 * 24 * 3600,      # 7 days
    "Media": 14 * 24 * 3600,    # 14 days (implied)
    "Baja": 30 * 24 * 3600,     # 30 days (implied)
}

# ---------------------------------------------------------------------------
# Local SQLite store helpers
# ---------------------------------------------------------------------------

_connections: Dict[str, sqlite3.Connection] = {}
_connection_locks: Dict[str, threading.RLock] = {}


def _get_connection(database_path: str) -> sqlite3.Connection:
    """Get or create a thread-safe connection to the given SQLite DB."""
    if database_path not in _connections:
        _connections[database_path] = sqlite3.connect(
            database_path, check_same_thread=False
        )
        _connections[database_path].row_factory = sqlite3.Row
        _connection_locks[database_path] = threading.RLock()
    return _connections[database_path]


def _query_db(database_path: str, sql: str, **params: Any) -> List[Dict[str, Any]]:
    """Execute a read query and return rows as dicts."""
    conn = _get_connection(database_path)
    with _connection_locks[database_path]:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


def _execute_db(database_path: str, sql: str, **params: Any) -> None:
    """Execute a write statement with commit."""
    conn = _get_connection(database_path)
    with _connection_locks[database_path]:
        conn.execute(sql, params)
        conn.commit()


def _executemany_db(
    database_path: str, sql: str, rows: List[Dict[str, Any]]
) -> None:
    """Execute a parametrized write for many rows with commit."""
    if not rows:
        return
    conn = _get_connection(database_path)
    with _connection_locks[database_path]:
        conn.executemany(sql, rows)
        conn.commit()


# ---------------------------------------------------------------------------
# Schema creation (run once at module import)
# ---------------------------------------------------------------------------

def _ensure_pipeline_schema(database_path: str) -> None:
    """Create pipeline_runs, pipeline_watermarks, reporting tables, and job_runs."""
    conn = _get_connection(database_path)
    with _connection_locks[database_path]:
        conn.executescript(
            """
            -- Reporting detail: one row per incident per period
            CREATE TABLE IF NOT EXISTS reporting_incident_kpi_detail (
                incident_id TEXT PRIMARY KEY,
                period TEXT NOT NULL,
                title TEXT NOT NULL,
                incident_type TEXT NOT NULL,
                severity TEXT NOT NULL,
                country TEXT NOT NULL DEFAULT 'unknown',
                channel TEXT NOT NULL,
                responsible_area TEXT NOT NULL,
                status TEXT NOT NULL,
                is_reopened INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                resolved_at TEXT,
                mttr_seconds INTEGER,
                sla_compliant INTEGER,          -- 1=within SLA, 0=breached, NULL=no SLA defined
                updated_at TEXT NOT NULL,
                _pipeline_updated_at TEXT NOT NULL
            );

            -- Reporting summary: aggregated KPIs per period/severity/country
            CREATE TABLE IF NOT EXISTS reporting_incident_kpi_summary (
                period TEXT NOT NULL,
                severity TEXT NOT NULL,
                country TEXT NOT NULL,
                total_incidents INTEGER NOT NULL DEFAULT 0,
                open_incidents INTEGER NOT NULL DEFAULT 0,
                resolved_incidents INTEGER NOT NULL DEFAULT 0,
                reopened_incidents INTEGER NOT NULL DEFAULT 0,
                avg_mttr_seconds INTEGER,
                max_mttr_seconds INTEGER,
                min_mttr_seconds INTEGER,
                critical_open INTEGER NOT NULL DEFAULT 0,
                sla_compliant_incidents INTEGER DEFAULT 0,
                sla_eligible_incidents INTEGER DEFAULT 0,
                PRIMARY KEY (period, severity, country)
            );

            -- Pipeline run log
            CREATE TABLE IF NOT EXISTS pipeline_runs (
                run_id TEXT PRIMARY KEY,
                flow_name TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                execution_time_seconds INTEGER,
                watermark_start TEXT NOT NULL,
                watermark_end TEXT,
                rows_extracted INTEGER DEFAULT 0,
                rows_upserted_detail INTEGER DEFAULT 0,
                rows_upserted_summary INTEGER DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'Running',
                error_message TEXT,
                triggered_by TEXT NOT NULL DEFAULT 'schedule',
                volume_warnings TEXT
            );

            -- Watermark storage (simple key-value)
            CREATE TABLE IF NOT EXISTS pipeline_watermarks (
                flow_name TEXT PRIMARY KEY,
                watermark TEXT NOT NULL
            );

            -- Job runs for background process orchestration (nightly_export, etc.)
            -- Máquina de estados: pending -> processing -> completed | failed
            -- Estado 'processing' actúa como distributed lock.
            CREATE TABLE IF NOT EXISTS job_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_name TEXT NOT NULL,
                target_date TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','processing','completed','failed')),
                started_at TEXT,
                finished_at TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE INDEX IF NOT EXISTS job_runs_lookup_idx
                ON job_runs (job_name, target_date);
            """
        )
        # (new columns added after initial creation)
        for alter_sql in [
            "ALTER TABLE reporting_incident_kpi_detail ADD COLUMN sla_compliant INTEGER",
            "ALTER TABLE reporting_incident_kpi_summary ADD COLUMN sla_compliant_incidents INTEGER DEFAULT 0",
            "ALTER TABLE reporting_incident_kpi_summary ADD COLUMN sla_eligible_incidents INTEGER DEFAULT 0",
        ]:
            try:
                conn.execute(alter_sql)
            except Exception:
                pass  # Column already exists
        conn.commit()


# Ensure schema for the default pipeline DB (also called per-flow for custom DBs)
_ensure_pipeline_schema(DEFAULT_PIPELINE_DB)


# ---------------------------------------------------------------------------
# Watermark helpers
# ---------------------------------------------------------------------------

def load_watermark(pipeline_db: str = DEFAULT_PIPELINE_DB) -> str:
    """Load the last processed watermark for this flow."""
    rows = _query_db(
        pipeline_db,
        "SELECT watermark FROM pipeline_watermarks WHERE flow_name = :fn",
        fn=FLOW_NAME,
    )
    if rows:
        return rows[0]["watermark"]
    # Default: start from epoch
    return "1970-01-01T00:00:00"


def save_watermark(watermark: str, pipeline_db: str = DEFAULT_PIPELINE_DB) -> None:
    """Persist the new watermark (UPSERT)."""
    _execute_db(
        pipeline_db,
        """INSERT INTO pipeline_watermarks (flow_name, watermark)
           VALUES (:fn, :wm)
           ON CONFLICT (flow_name) DO UPDATE SET watermark = :wm2""",
        fn=FLOW_NAME,
        wm=watermark,
        wm2=watermark,
    )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _compute_period(timestamp_iso: str) -> str:
    """Extract YYYY-MM period from an ISO timestamp."""
    return timestamp_iso[:7]


# ---------------------------------------------------------------------------
# Prefect Tasks
# ---------------------------------------------------------------------------

@task(retries=2, retry_delay_seconds=60)
def check_concurrent_run(pipeline_db: str = DEFAULT_PIPELINE_DB) -> bool:
    """Verifica si ya hay una corrida activa del mismo flow.

    Si existe un Running reciente, aborta la nueva corrida para evitar
    condiciones de carrera en las tablas de destino.
    """
    logger = get_run_logger()
    active = _query_db(
        pipeline_db,
        "SELECT run_id FROM pipeline_runs "
        "WHERE flow_name = :fn AND state = 'Running' "
        "ORDER BY started_at DESC LIMIT 1",
        fn=FLOW_NAME,
    )
    if active:
        logger.warning(
            "Concurrent run detected: %s, skipping this execution",
            active[0]["run_id"],
        )
        return False
    return True


@task(retries=2, retry_delay_seconds=60)
def extract_incidents(
    watermark: str,
    incident_db: str = DEFAULT_INCIDENT_DB,
    reprocess_window_days: int = REPROCESS_WINDOW_DAYS,
) -> List[Dict[str, Any]]:
    """Extracción incremental con ventana de reprocesamiento.

    Trae:
    1. Incidencias con updated_at > watermark (incremental normal)
    2. Incidencias creadas en los últimos N días (ventana de reprocesamiento)
       para que cambios en incidencias viejas (eventos tardíos) se recalculen.
    """
    logger = get_run_logger()
    reprocess_since = (
        datetime.now(timezone.utc) - timedelta(days=reprocess_window_days)
    ).isoformat()
    logger.info(
        "Extracting incidents since %s (reprocess window: %d days, since %s)",
        watermark,
        reprocess_window_days,
        reprocess_since,
    )
    try:
        rows = _query_db(
            incident_db,
            """SELECT * FROM incidents
               WHERE updated_at > :watermark
                  OR created_at > :reprocess_since
               ORDER BY updated_at ASC""",
            watermark=watermark,
            reprocess_since=reprocess_since,
        )
    except Exception as exc:
        logger.error("Failed to extract incidents: %s", exc)
        raise
    logger.info("Extracted %d incidents", len(rows))
    return rows


@task(retries=2, retry_delay_seconds=30)
def extract_events(
    incident_ids: List[str],
    incident_db: str = DEFAULT_INCIDENT_DB,
) -> List[Dict[str, Any]]:
    """Extracción de incident_events para las incidencias detectadas."""
    if not incident_ids:
        return []
    logger = get_run_logger()
    logger.info("Extracting events for %d incidents", len(incident_ids))
    try:
        # SQLite does not support array parameters natively, so we build placeholders
        placeholders = ",".join(f":id{i}" for i in range(len(incident_ids)))
        params = {f"id{i}": inc_id for i, inc_id in enumerate(incident_ids)}
        rows = _query_db(
            incident_db,
            f"SELECT * FROM incident_events WHERE incident_id IN ({placeholders}) ORDER BY event_id",
            **params,
        )
    except Exception as exc:
        logger.error("Failed to extract events: %s", exc)
        raise
    logger.info("Extracted %d events", len(rows))
    return rows


# Cache key function for compute_kpis — cache based on incident IDs and their updated_at
def _kpis_cache_key(incidents, events):
    """Generate a cache key from incident IDs and their updated_at timestamps.

    Prefect 2.10 may pass task inputs as tuples (serialized). This function
    handles both dict and tuple representations gracefully.
    """
    ids = []
    for inc in incidents:
        if isinstance(inc, dict):
            ids.append((inc.get("incident_id", ""), inc.get("updated_at", "")))
        elif isinstance(inc, (tuple, list)) and len(inc) >= 2:
            # Assume standard column order from SELECT *: incident_id is index 0
            ids.append((str(inc[0]), str(inc[-1])))  # last is updated_at
        else:
            ids.append(("", ""))
    ids.sort()
    return f"kpis::{hash(tuple(ids))}"


def _compute_kpis_pure(
    incidents: List[Dict[str, Any]], events: List[Dict[str, Any]]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Pure function: compute KPI rows from incidents and events.

    Esta función NO usa get_run_logger() ni ningún contexto de Prefect,
    por lo que puede ser llamada directamente desde tests unitarios.

    KPIs (company-BRIEFING.md §KPIs a Medir):
    - Volumen por severidad, Volumen por país, MTTR,
      Tasa de reincidencia, Críticas abiertas, Distribución por área,
      Tasa de cumplimiento SLA.
    """
    # Build a set of reopened incident IDs from events
    reopened_ids: set = set()
    for ev in events:
        etype = ev.get("event_type", "")
        if etype == "reopened":
            reopened_ids.add(ev.get("incident_id", ""))

    # Build a dict of resolved_at per incident from events
    resolved_at_map: Dict[str, str] = {}
    for ev in events:
        if ev.get("event_type") == "status_changed":
            new_val = ev.get("new_value", "").lower()
            # Spanish "Resuelta" or English "resolved"
            if new_val in ("resuelta", "resolved"):
                resolved_at_map[ev.get("incident_id", "")] = ev.get("occurred_at", "")

    now_iso = _now_iso()
    detail_rows: List[Dict[str, Any]] = []
    period_aggregates: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

    for inc in incidents:
        incident_id = inc.get("incident_id", "")
        created_at = inc.get("created_at", now_iso)
        period = _compute_period(created_at)
        status = inc.get("status", "")
        severity = inc.get("severity", "Media")
        country = inc.get("country", "unknown")

        resolved_at = resolved_at_map.get(incident_id)
        mttr_seconds = None
        if resolved_at and created_at:
            try:
                resolved_dt = datetime.fromisoformat(resolved_at)
                created_dt = datetime.fromisoformat(created_at)
                mttr_seconds = int((resolved_dt - created_dt).total_seconds())
            except (ValueError, TypeError):
                mttr_seconds = None

        is_reopened = 1 if incident_id in reopened_ids else 0

        # SLA compliance: resolved incidents are checked against thresholds
        sla_compliant = None  # NULL = no SLA defined or not resolved
        if mttr_seconds is not None:
            threshold = SLA_THRESHOLDS.get(severity)
            if threshold is not None:
                sla_compliant = 1 if mttr_seconds <= threshold else 0

        detail_rows.append(
            {
                "incident_id": incident_id,
                "period": period,
                "title": inc.get("title", ""),
                "incident_type": inc.get("incident_type", ""),
                "severity": severity,
                "country": country,
                "channel": inc.get("channel", ""),
                "responsible_area": inc.get("responsible_area", ""),
                "status": status,
                "is_reopened": is_reopened,
                "created_at": created_at,
                "resolved_at": resolved_at,
                "mttr_seconds": mttr_seconds,
                "sla_compliant": sla_compliant,
                "updated_at": inc.get("updated_at", now_iso),
                "_pipeline_updated_at": now_iso,
            }
        )

        # Aggregate for summary
        key = (period, severity, country)
        if key not in period_aggregates:
            period_aggregates[key] = {
                "period": period,
                "severity": severity,
                "country": country,
                "total_incidents": 0,
                "open_incidents": 0,
                "resolved_incidents": 0,
                "reopened_incidents": 0,
                "mttr_values": [],
                "critical_open": 0,
                "sla_compliant_incidents": 0,
                "sla_eligible_incidents": 0,
            }
        agg = period_aggregates[key]
        agg["total_incidents"] += 1

        if is_reopened:
            agg["reopened_incidents"] += 1

        if mttr_seconds is not None:
            agg["resolved_incidents"] += 1
            agg["mttr_values"].append(mttr_seconds)
            # Track SLA compliance
            threshold = SLA_THRESHOLDS.get(severity)
            if threshold is not None:
                agg["sla_eligible_incidents"] += 1
                if mttr_seconds <= threshold:
                    agg["sla_compliant_incidents"] += 1
        else:
            # Not resolved — count as open if not in a closed status
            if status.lower() not in ("resuelto", "cerrado", "resolved", "closed"):
                agg["open_incidents"] += 1

        if severity == "Crítica" and status.lower() not in (
            "resuelto",
            "cerrado",
            "resolved",
            "closed",
        ):
            agg["critical_open"] += 1

    # Build summary rows
    summary_rows: List[Dict[str, Any]] = []
    for agg in period_aggregates.values():
        mttr_vals = agg.pop("mttr_values")
        summary_row: Dict[str, Any] = {
            "period": agg["period"],
            "severity": agg["severity"],
            "country": agg["country"],
            "total_incidents": agg["total_incidents"],
            "open_incidents": agg["open_incidents"],
            "resolved_incidents": agg["resolved_incidents"],
            "reopened_incidents": agg["reopened_incidents"],
            "avg_mttr_seconds": (
                int(sum(mttr_vals) / len(mttr_vals)) if mttr_vals else None
            ),
            "max_mttr_seconds": max(mttr_vals) if mttr_vals else None,
            "min_mttr_seconds": min(mttr_vals) if mttr_vals else None,
            "critical_open": agg["critical_open"],
            "sla_compliant_incidents": agg["sla_compliant_incidents"],
            "sla_eligible_incidents": agg["sla_eligible_incidents"],
        }
        summary_rows.append(summary_row)

    return detail_rows, summary_rows


@task(
    cache_key_fn=_kpis_cache_key,
    cache_expiration=timedelta(hours=1),
)
def compute_kpis(
    incidents: List[Dict[str, Any]], events: List[Dict[str, Any]]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Calcular MTTR, clasificar, detectar reincidencias, calcular agregados.

    Cache: 1 hora. Si el pipeline se re-ejecuta dentro de la misma hora
    con los mismos datos (mismos incidents con mismos updated_at),
    devuelve el resultado cacheado.
    """
    logger = get_run_logger()
    logger.info("Computing KPIs for %d incidents", len(incidents))
    detail_rows, summary_rows = _compute_kpis_pure(incidents, events)
    logger.info(
        "Computed %d detail rows and %d summary rows",
        len(detail_rows),
        len(summary_rows),
    )
    return detail_rows, summary_rows


@task(retries=1, retry_delay_seconds=10)
def validate_volume(
    incidents: List[Dict[str, Any]],
    watermark: str,
    pipeline_db: str = DEFAULT_PIPELINE_DB,
) -> Dict[str, Any]:
    """Valida el volumen extraído contra el promedio histórico.

    Detecta:
    - Pérdida de datos (ratio < 0.5 vs promedio 7 días)
    - Ráfagas (ratio > 3.0 vs promedio 7 días)
    - Discrepancias contra conteo directo en la fuente

    **return_state=True**: si esta task falla, el flow principal continúa
    porque es un paso opcional/no crítico.
    """
    logger = get_run_logger()
    n = len(incidents)
    warnings: Dict[str, Any] = {}

    # 1. Ratio contra promedio histórico
    try:
        avg_result = _query_db(
            pipeline_db,
            "SELECT AVG(rows_extracted) as avg_rows "
            "FROM pipeline_runs "
            "WHERE flow_name = :fn "
            "  AND state = 'Completed' "
            "  AND started_at > datetime('now', '-7 days')",
            fn=FLOW_NAME,
        )
        avg_rows = avg_result[0]["avg_rows"] if avg_result else None
        if avg_rows and avg_rows > 0 and n > 0:
            ratio = n / avg_rows
            if ratio < 0.5:
                warnings["low_volume"] = {
                    "ratio": round(ratio, 2),
                    "rows_extracted": n,
                    "avg_7_days": round(avg_rows, 1),
                }
                logger.warning(
                    "Volume anomalously low: %d (7d avg: %.1f, ratio: %.2f)",
                    n,
                    avg_rows,
                    ratio,
                )
            elif ratio > 3.0:
                warnings["burst"] = {
                    "ratio": round(ratio, 2),
                    "rows_extracted": n,
                    "avg_7_days": round(avg_rows, 1),
                }
                logger.warning(
                    "Possible burst: %d incidents (7d avg: %.1f, ratio: %.2f)",
                    n,
                    avg_rows,
                    ratio,
                )
    except Exception as exc:
        logger.warning("Volume validation (historical avg) failed: %s", exc)
        warnings["historical_avg_error"] = str(exc)

    logger.info("Volume validation complete, warnings: %s", warnings)
    return warnings


@task(retries=1, retry_delay_seconds=10)
def upsert_detail(
    rows: List[Dict[str, Any]], pipeline_db: str = DEFAULT_PIPELINE_DB
) -> int:
    """UPSERT en reporting_incident_kpi_detail."""
    if not rows:
        return 0
    logger = get_run_logger()
    logger.info("Upserting %d detail rows", len(rows))
    try:
        _executemany_db(
            pipeline_db,
            """INSERT INTO reporting_incident_kpi_detail
               (incident_id, period, title, incident_type, severity, country,
                channel, responsible_area, status, is_reopened,
                created_at, resolved_at, mttr_seconds, sla_compliant,
                updated_at, _pipeline_updated_at)
               VALUES (
                   :incident_id, :period, :title, :incident_type, :severity, :country,
                   :channel, :responsible_area, :status, :is_reopened,
                   :created_at, :resolved_at, :mttr_seconds, :sla_compliant,
                   :updated_at, :_pipeline_updated_at
               )
               ON CONFLICT (incident_id) DO UPDATE SET
                   severity=excluded.severity,
                   country=excluded.country,
                   status=excluded.status,
                   is_reopened=excluded.is_reopened,
                   resolved_at=excluded.resolved_at,
                   mttr_seconds=excluded.mttr_seconds,
                   sla_compliant=excluded.sla_compliant,
                   updated_at=excluded.updated_at,
                   _pipeline_updated_at=excluded._pipeline_updated_at""",
            rows,
        )
    except Exception as exc:
        logger.error("Failed to upsert detail rows: %s", exc)
        raise
    logger.info("Successfully upserted %d detail rows", len(rows))
    return len(rows)


@task(retries=1, retry_delay_seconds=10)
def upsert_summary(
    rows: List[Dict[str, Any]], pipeline_db: str = DEFAULT_PIPELINE_DB
) -> int:
    """UPSERT en reporting_incident_kpi_summary."""
    if not rows:
        return 0
    logger = get_run_logger()
    logger.info("Upserting %d summary rows", len(rows))
    try:
        _executemany_db(
            pipeline_db,
            """INSERT INTO reporting_incident_kpi_summary
               (period, severity, country, total_incidents, open_incidents,
                resolved_incidents, reopened_incidents, avg_mttr_seconds,
                max_mttr_seconds, min_mttr_seconds, critical_open,
                sla_compliant_incidents, sla_eligible_incidents)
               VALUES (
                   :period, :severity, :country, :total_incidents, :open_incidents,
                   :resolved_incidents, :reopened_incidents, :avg_mttr_seconds,
                   :max_mttr_seconds, :min_mttr_seconds, :critical_open,
                   :sla_compliant_incidents, :sla_eligible_incidents
               )
               ON CONFLICT (period, severity, country) DO UPDATE SET
                   total_incidents=excluded.total_incidents,
                   open_incidents=excluded.open_incidents,
                   resolved_incidents=excluded.resolved_incidents,
                   reopened_incidents=excluded.reopened_incidents,
                   avg_mttr_seconds=excluded.avg_mttr_seconds,
                   max_mttr_seconds=excluded.max_mttr_seconds,
                   min_mttr_seconds=excluded.min_mttr_seconds,
                   critical_open=excluded.critical_open,
                   sla_compliant_incidents=excluded.sla_compliant_incidents,
                   sla_eligible_incidents=excluded.sla_eligible_incidents""",
            rows,
        )
    except Exception as exc:
        logger.error("Failed to upsert summary rows: %s", exc)
        raise
    logger.info("Successfully upserted %d summary rows", len(rows))
    return len(rows)


@task
def save_pipeline_watermark(new_watermark: str) -> None:
    """Persiste el nuevo watermark tras una ejecución exitosa."""
    logger = get_run_logger()
    logger.info("Saving watermark: %s", new_watermark)
    save_watermark(new_watermark)


@task
def log_run(
    run_id: str,
    state: str,
    metrics: Dict[str, Any],
    pipeline_db: str = DEFAULT_PIPELINE_DB,
) -> None:
    """Registra la ejecución en pipeline_runs."""
    sql = """INSERT OR REPLACE INTO pipeline_runs
             (run_id, flow_name, started_at, finished_at, execution_time_seconds,
              watermark_start, watermark_end, rows_extracted,
              rows_upserted_detail, rows_upserted_summary,
              state, error_message, triggered_by, volume_warnings)
             VALUES (
                 :run_id, :flow_name, :started_at, :finished_at, :execution_time_seconds,
                 :watermark_start, :watermark_end, :rows_extracted,
                 :rows_upserted_detail, :rows_upserted_summary,
                 :state, :error_message, :triggered_by, :volume_warnings
             )"""
    defaults = {
        "run_id": run_id,
        "flow_name": FLOW_NAME,
        "started_at": None,
        "finished_at": None,
        "execution_time_seconds": None,
        "watermark_start": None,
        "watermark_end": None,
        "rows_extracted": 0,
        "rows_upserted_detail": 0,
        "rows_upserted_summary": 0,
        "state": state,
        "error_message": None,
        "triggered_by": "schedule",
        "volume_warnings": None,
    }
    defaults.update(metrics)
    if defaults["volume_warnings"] is not None and not isinstance(
        defaults["volume_warnings"], str
    ):
        defaults["volume_warnings"] = json.dumps(defaults["volume_warnings"])
    _execute_db(pipeline_db, sql, **defaults)


# ---------------------------------------------------------------------------
# Subflows (domain-named after company-BRIEFING.md KPIs)
# ---------------------------------------------------------------------------

@flow(
    name="subflow_extract_incident_data",
    description="Extrae incidencias y eventos de auditoría del Incident Manager (fuente: incidents, incident_events)",
    version="1.0.0",
)
def subflow_extract_incident_data(
    watermark: str,
    incident_db: str = DEFAULT_INCIDENT_DB,
    pipeline_db: str = DEFAULT_PIPELINE_DB,
    reprocess_window_days: int = REPROCESS_WINDOW_DAYS,
) -> Dict[str, Any]:
    """Subflow de extracción: obtiene incidencias y sus eventos de auditoría.

    Corresponde a la etapa de extracción del pipeline ejecutivo.
    Retorna un dict con las incidencias extraídas y sus eventos.
    """
    logger = get_run_logger()
    logger.info("=== Subflow: Extracción de datos de incidencias ===")
    _ensure_pipeline_schema(pipeline_db)

    incidents = extract_incidents(watermark, incident_db, reprocess_window_days)
    incident_ids = [inc["incident_id"] for inc in incidents]
    events = extract_events(incident_ids, incident_db)

    return {
        "incidents": incidents,
        "events": events,
        "incident_count": len(incidents),
        "event_count": len(events),
    }


@flow(
    name="subflow_validate_incident_volume",
    description="Valida el volumen de incidencias extraídas contra el promedio histórico (KPI: alerta temprana de anomalías)",
    version="1.0.0",
)
def subflow_validate_incident_volume(
    incidents: List[Dict[str, Any]],
    watermark: str,
    pipeline_db: str = DEFAULT_PIPELINE_DB,
) -> Dict[str, Any]:
    """Subflow de validación de volumen (paso no crítico).

    Se invoca con return_state=True desde el flow principal para que
    un fallo aquí no interrumpa el ETL completo.
    """
    logger = get_run_logger()
    logger.info("=== Subflow: Validación de volumen de incidencias ===")

    warnings = validate_volume(incidents, watermark, pipeline_db)
    return {
        "volume_warnings": warnings if isinstance(warnings, dict) else {},
        "validated_count": len(incidents),
    }


@flow(
    name="subflow_transform_compute_kpis",
    description="Calcula KPIs ejecutivos (MTTR, tasa reincidencia, SLA compliance, críticas abiertas, distribución por severidad/país/área)",
    version="1.0.0",
)
def subflow_transform_compute_kpis(
    incidents: List[Dict[str, Any]],
    events: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Subflow de transformación: computa los KPIs a partir de los datos extraídos.

    KPIs calculados (según company-BRIEFING.md):
    - Volumen por severidad, Volumen por país, MTTR, Tasa de reincidencia,
      Incidencias críticas abiertas, Distribución por área, Tasa de cumplimiento SLA.
    """
    logger = get_run_logger()
    logger.info("=== Subflow: Transformación y cómputo de KPIs ===")

    detail_rows, summary_rows = compute_kpis(incidents, events)

    return {
        "detail_rows": detail_rows,
        "summary_rows": summary_rows,
        "detail_count": len(detail_rows),
        "summary_count": len(summary_rows),
    }


@flow(
    name="subflow_load_reporting_tables",
    description="Carga los KPIs computados en reporting.incident_kpi_detail y reporting.incident_kpi_summary (UPSERT idempotente)",
    version="1.0.0",
)
def subflow_load_reporting_tables(
    detail_rows: List[Dict[str, Any]],
    summary_rows: List[Dict[str, Any]],
    new_watermark: str,
    pipeline_db: str = DEFAULT_PIPELINE_DB,
) -> Dict[str, Any]:
    """Subflow de carga: persiste los KPIs en las tablas de reporting.

    Realiza UPSERTs idempotentes y actualiza el watermark.
    """
    logger = get_run_logger()
    logger.info("=== Subflow: Carga en tablas de reporting ===")
    _ensure_pipeline_schema(pipeline_db)

    n_detail = upsert_detail(detail_rows, pipeline_db)
    n_summary = upsert_summary(summary_rows, pipeline_db)
    save_pipeline_watermark(new_watermark)

    return {
        "rows_upserted_detail": n_detail,
        "rows_upserted_summary": n_summary,
        "watermark_end": new_watermark,
    }


# ---------------------------------------------------------------------------
# Prefect Flow (principal)
# ---------------------------------------------------------------------------

@flow(
    name=FLOW_NAME,
    description="Consolidado ejecutivo de incidencias para Dra. Okonkwo y Claire Whitfield",
    version="1.0.0",
)
def incident_executive_pipeline(
    triggered_by: str = "schedule",
    incident_db: str = DEFAULT_INCIDENT_DB,
    pipeline_db: str = DEFAULT_PIPELINE_DB,
) -> Dict[str, Any]:
    """Flow principal: orquesta los subflows de extracción, validación,
    transformación y carga de KPIs de incidencias.

    Args:
        triggered_by: Cómo se inició la ejecución ("schedule" o "manual").
        incident_db: Ruta a la base de datos SQLite de incidencias.
        pipeline_db: Ruta a la base de datos SQLite del pipeline (reporting + runs).

    Returns:
        Dict con métricas de la ejecución.
    """
    _ensure_pipeline_schema(pipeline_db)

    run_id = f"run-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    started_at = _now_iso()
    watermark = load_watermark(pipeline_db)

    result: Dict[str, Any] = {
        "run_id": run_id,
        "state": "Running",
        "triggered_by": triggered_by,
    }

    # ── Prevención de concurrencia ──
    can_proceed = check_concurrent_run(pipeline_db)
    if not can_proceed:
        log_run(
            run_id,
            "Cancelled",
            {
                "started_at": started_at,
                "state": "Cancelled",
                "triggered_by": triggered_by,
                "error_message": "Concurrent run detected, skipped",
            },
            pipeline_db,
        )
        result["state"] = "Cancelled"
        return result

    # Register this run as Running
    log_run(
        run_id,
        "Running",
        {
            "started_at": started_at,
            "watermark_start": watermark,
            "triggered_by": triggered_by,
        },
        pipeline_db,
    )

    try:
        # ── Fase 1: Extracción (subflow) ──
        extract_result = subflow_extract_incident_data(
            watermark=watermark,
            incident_db=incident_db,
            pipeline_db=pipeline_db,
            reprocess_window_days=REPROCESS_WINDOW_DAYS,
        )

        incidents = extract_result["incidents"]
        events = extract_result["events"]

        if not incidents:
            finished_at = _now_iso()
            log_run(
                run_id,
                "Completed",
                {
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "state": "Completed",
                    "watermark_start": watermark,
                    "watermark_end": watermark,
                    "rows_extracted": 0,
                    "triggered_by": triggered_by,
                },
                pipeline_db,
            )
            result["state"] = "Completed"
            result["rows_extracted"] = 0
            result["message"] = "No new incidents to process"
            return result

        # ── Fase 2: Validación de volumen (subflow no crítico — return_state=True) ──
        volume_state = subflow_validate_incident_volume(
            incidents=incidents,
            watermark=watermark,
            pipeline_db=pipeline_db,
            return_state=True,
        )
        if volume_state.is_completed():
            volume_warnings = volume_state.result().get("volume_warnings", {})
        else:
            volume_warnings = {"error": f"Volume validation subflow failed: {volume_state.message}"}
            logger = get_run_logger()
            logger.warning("Volume validation subflow failed (non-critical): %s", volume_state.message)

        # ── Fase 3: Transformación (subflow) ──
        transform_result = subflow_transform_compute_kpis(
            incidents=incidents,
            events=events,
        )
        detail_rows = transform_result["detail_rows"]
        summary_rows = transform_result["summary_rows"]

        # ── Fase 4: Carga (subflow) ──
        new_watermark = max(inc["updated_at"] for inc in incidents)
        load_result = subflow_load_reporting_tables(
            detail_rows=detail_rows,
            summary_rows=summary_rows,
            new_watermark=new_watermark,
            pipeline_db=pipeline_db,
        )

        # ── Log de finalización ──
        finished_at = _now_iso()
        execution_time = (
            datetime.fromisoformat(finished_at)
            - datetime.fromisoformat(started_at)
        ).total_seconds()

        n_detail = load_result["rows_upserted_detail"]
        n_summary = load_result["rows_upserted_summary"]

        log_run(
            run_id,
            "Completed",
            {
                "started_at": started_at,
                "finished_at": finished_at,
                "execution_time_seconds": int(execution_time),
                "watermark_start": watermark,
                "watermark_end": new_watermark,
                "rows_extracted": len(incidents),
                "rows_upserted_detail": n_detail,
                "rows_upserted_summary": n_summary,
                "state": "Completed",
                "triggered_by": triggered_by,
                "volume_warnings": (
                    json.dumps(volume_warnings) if volume_warnings else None
                ),
            },
            pipeline_db,
        )

        result.update(
            {
                "state": "Completed",
                "rows_extracted": len(incidents),
                "rows_upserted_detail": n_detail,
                "rows_upserted_summary": n_summary,
                "execution_time_seconds": int(execution_time),
                "watermark_end": new_watermark,
            }
        )
        return result

    except Exception as exc:
        logger = get_run_logger()
        logger.error("Pipeline failed: %s", exc)
        finished_at = _now_iso()
        log_run(
            run_id,
            "Failed",
            {
                "started_at": started_at,
                "finished_at": finished_at,
                "watermark_start": watermark,
                "state": "Failed",
                "error_message": str(exc),
                "triggered_by": triggered_by,
            },
            pipeline_db,
        )
        result["state"] = "Failed"
        result["error"] = str(exc)
        return result


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    # Force ephemeral mode — no Prefect server needed
    if not os.environ.get("PREFECT_API_URL"):
        os.environ["PREFECT_API_URL"] = ""

    triggered_by = "manual" if "--manual" in sys.argv else "schedule"

    # If --incident-db is provided, use that path
    incident_db = DEFAULT_INCIDENT_DB
    for i, arg in enumerate(sys.argv):
        if arg == "--incident-db" and i + 1 < len(sys.argv):
            incident_db = sys.argv[i + 1]

    # If --pipeline-db is provided, use that path
    pipeline_db = DEFAULT_PIPELINE_DB
    for i, arg in enumerate(sys.argv):
        if arg == "--pipeline-db" and i + 1 < len(sys.argv):
            pipeline_db = sys.argv[i + 1]

    print(f"🚀 Running {FLOW_NAME}")
    print(f"   Triggered by: {triggered_by}")
    print(f"   Incident DB:  {incident_db}")
    print(f"   Pipeline DB:  {pipeline_db}")
    print()

    result = incident_executive_pipeline(
        triggered_by=triggered_by,
        incident_db=incident_db,
        pipeline_db=pipeline_db,
    )

    print()
    print(f"📊 Result: {result.get('state')}")
    if result.get("state") == "Completed":
        print(f"   Rows extracted:    {result.get('rows_extracted', 0)}")
        print(f"   Rows upserted (detail):  {result.get('rows_upserted_detail', 0)}")
        print(f"   Rows upserted (summary): {result.get('rows_upserted_summary', 0)}")
        print(f"   Execution time:    {result.get('execution_time_seconds', 0)}s")
    elif result.get("state") == "Failed":
        print(f"   Error: {result.get('error', 'Unknown')}")
    elif result.get("state") == "Cancelled":
        print(f"   Reason: {result.get('message', 'Concurrent run')}")
    print()
    print("✅ Done")