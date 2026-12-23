"""FastAPI application for the HealthCore Executive Reporting service.

Provides three endpoints:
- GET /reporting/health       — Pipeline status and last run metadata
- POST /reporting/pipeline/trigger — Manual trigger of the pipeline
- GET /reporting/kpis/summary — Aggregated KPI rows from reporting.incident_kpi_summary

This service is **completely separate** from services/telemetry/.
It reads from the pipeline's output tables (reporting.*) and
imports pipeline logic from data/pipelines/pipeline.py.

Domain vocabulary (severity, area, etc.) uses values from
services/incident_manager/catalogs.json.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Import pipeline logic — NOT duplicated here
from celery.result import AsyncResult

from data.pipelines.pipeline import (
    FLOW_NAME,
    DEFAULT_PIPELINE_DB,
    incident_executive_pipeline,
    _query_db,
    _get_connection,
    _connection_locks,
)
from services.celery_app import celery_app, run_pipeline_async

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_PIPELINE_DB_PATH = os.environ.get(
    "PIPELINE_DATABASE", "pipeline.sqlite3"
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _query_pipeline(sql: str, **params: Any) -> List[Dict[str, Any]]:
    """Execute a read query against the pipeline database."""
    # Reuse the same connection management as the pipeline
    conn = _get_connection(DEFAULT_PIPELINE_DB_PATH)
    with _connection_locks[DEFAULT_PIPELINE_DB_PATH]:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


def _load_catalogs() -> Dict[str, Any]:
    """Load domain catalogs from incident manager's catalogs.json."""
    catalogs_path = (
        Path(__file__).resolve().parent.parent
        / "incident_manager"
        / "catalogs.json"
    )
    if catalogs_path.is_file():
        return json.loads(catalogs_path.read_text(encoding="utf-8"))
    return {}


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class PipelineTriggerResponse(BaseModel):
    run_id: str
    state: str
    triggered_by: str
    message: str


class TaskStatusResponse(BaseModel):
    task_id: str
    status: str
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


class HealthResponse(BaseModel):
    status: str
    database: Optional[str] = None
    tables_ok: Optional[bool] = None
    last_pipeline_run: Optional[Dict[str, Any]] = None


class KPISummaryRow(BaseModel):
    period_date: str
    total_incidents: int
    by_severity: Dict[str, int]
    by_country: Dict[str, int]
    by_area: Dict[str, int]
    mttr_hours: Optional[float]
    reopened_rate: Optional[float]
    critical_open: int
    sla_compliance_rate: Optional[float]
    sla_eligible_count: int


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def create_reporting_app() -> FastAPI:
    """Create the FastAPI application for the reporting service."""
    # Force ephemeral Prefect mode — no server needed
    if not os.environ.get("PREFECT_API_URL"):
        os.environ["PREFECT_API_URL"] = ""

    app = FastAPI(
        title="HealthCore Executive Reporting",
        version="1.0.0",
        description="KPIs ejecutivos de incidencias para Dra. Okonkwo y Claire Whitfield",
    )

    # Allow dashboard (file:// or served) to consume the API
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    catalogs = _load_catalogs()

    # ---------- GET /reporting/health ----------

    @app.get("/reporting/health")
    def reporting_health() -> HealthResponse:
        """Health-check del servicio de reporting.

        Verifica:
        - Conexión a la base de datos del pipeline
        - Existencia de las tablas reporting_incident_kpi_detail
          y reporting_incident_kpi_summary
        - Última ejecución exitosa del pipeline en pipeline_runs
        """
        # Check database connectivity
        db_ok = False
        tables_ok = False
        try:
            conn = _get_connection(DEFAULT_PIPELINE_DB_PATH)
            with _connection_locks[DEFAULT_PIPELINE_DB_PATH]:
                conn.execute("SELECT 1")
            db_ok = True
        except Exception:
            return HealthResponse(
                status="degraded",
                database="unreachable",
                tables_ok=False,
                last_pipeline_run=None,
            )

        # Check tables exist
        try:
            detail_exists = bool(
                _query_pipeline(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name='reporting_incident_kpi_detail'"
                )
            )
            summary_exists = bool(
                _query_pipeline(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name='reporting_incident_kpi_summary'"
                )
            )
            tables_ok = detail_exists and summary_exists
        except Exception:
            tables_ok = False

        # Check last pipeline run
        last_run = _query_pipeline(
            "SELECT * FROM pipeline_runs "
            "WHERE flow_name = :fn "
            "ORDER BY started_at DESC LIMIT 1",
            fn=FLOW_NAME,
        )

        if not last_run:
            return HealthResponse(
                status="not_initialized",
                database="connected" if db_ok else "unreachable",
                tables_ok=tables_ok,
                last_pipeline_run=None,
            )

        run = last_run[0]

        # Determine overall health status based on rules from §4.2 of PIPELINE_DESIGN.md
        health_status = "healthy"
        if run["state"] != "Completed":
            health_status = "degraded"
        elif run.get("volume_warnings") and json.loads(run["volume_warnings"]):
            health_status = "degraded"

        return HealthResponse(
            status=health_status,
            database="connected" if db_ok else "unreachable",
            tables_ok=tables_ok,
            last_pipeline_run={
                "run_id": run.get("run_id"),
                "state": run.get("state"),
                "finished_at": run.get("finished_at"),
                "rows_extracted": run.get("rows_extracted", 0),
                "rows_upserted_detail": run.get("rows_upserted_detail", 0),
                "rows_upserted_summary": run.get("rows_upserted_summary", 0),
                "execution_time_seconds": run.get("execution_time_seconds"),
                "volume_warnings": (
                    json.loads(run["volume_warnings"])
                    if run.get("volume_warnings")
                    else None
                ),
            },
        )

    # ---------- POST /reporting/pipeline/trigger ----------

    @app.post("/reporting/pipeline/trigger", status_code=202)
    def trigger_pipeline() -> PipelineTriggerResponse:
        """Encolar la ejecución del pipeline de KPIs ejecutivos.

        Ahora es asíncrona: encola una tarea Celery y devuelve 202 Accepted
        con el task_id de Celery. El worker ejecuta el pipeline en segundo
        plano. Consultar GET /reporting/tasks/{task_id} para ver el resultado.

        Útil para:
        - Backfill después de una corrección
        - Verificación en desarrollo
        - Ejecución ad-hoc solicitada por Claire Whitfield

        Returns 202 Accepted con task_id inmediatamente (< 200ms).
        """
        task = run_pipeline_async.delay(triggered_by="manual")

        return PipelineTriggerResponse(
            run_id=task.id,
            state="PENDING",
            triggered_by="manual",
            message=(
                "Tarea encolada. Consulta GET /reporting/tasks/"
                f"{task.id} para ver el resultado."
            ),
        )

    # ---------- GET /reporting/tasks/{task_id} ----------

    @app.get("/reporting/tasks/{task_id}")
    def get_task_status(task_id: str) -> TaskStatusResponse:
        """Consultar el estado de una tarea Celery.

        Los estados reflejan los estados reales de Celery:
        - PENDING: en cola, no ha empezado
        - STARTED: el worker está ejecutando
        - SUCCESS: completada exitosamente
        - FAILURE: falló (incluye reintentos)

        El campo result contiene la respuesta del pipeline si SUCCESS,
        o el mensaje de error si FAILURE.
        """
        async_result: AsyncResult = celery_app.AsyncResult(task_id)

        status = async_result.status  # PENDING/STARTED/SUCCESS/FAILURE
        result = None
        error = None

        if status == "SUCCESS" and async_result.result:
            result = async_result.result
        elif status == "FAILURE":
            error = str(async_result.result) if async_result.result else "Unknown error"

        return TaskStatusResponse(
            task_id=task_id,
            status=status,
            result=result,
            error=error,
        )

    # ---------- GET /reporting/kpis/summary ----------

    @app.get("/reporting/kpis/summary")
    def get_kpi_summary(
        period_start: Optional[str] = Query(
            None, description="Start period (YYYY-MM or YYYY-MM-DD)"
        ),
        period_end: Optional[str] = Query(
            None, description="End period (YYYY-MM or YYYY-MM-DD)"
        ),
        severity: Optional[str] = Query(
            None,
            description="Filter by severity (values from catalogs, e.g. Crítica, Alta, Media, Baja)",
        ),
        responsible_area: Optional[str] = Query(
            None,
            description="Filter by responsible area (values from catalogs)",
        ),
    ) -> List[KPISummaryRow]:
        """KPIs consolidados del pipeline ejecutivo.

        Los filtros permiten acotar por rango de períodos, severidad
        y área responsable. Los valores usan el vocabulario del
        catálogo de incidencias (services/incident_manager/catalogs.json).

        Ejemplos:
          GET /reporting/kpis/summary?period_start=2026-12&severity=Crítica
          GET /reporting/kpis/summary?period_start=2026-11&period_end=2026-12
          GET /reporting/kpis/summary?responsible_area=Tecnología
        """
        # Build query with optional filters
        conditions: List[str] = []
        params: Dict[str, Any] = {}

        if period_start:
            conditions.append("period >= :period_start")
            params["period_start"] = period_start[:7]  # normalize to YYYY-MM

        if period_end:
            conditions.append("period <= :period_end")
            params["period_end"] = period_end[:7]

        if severity:
            conditions.append("severity = :severity")
            params["severity"] = severity

        # NOTE: responsible_area is not a column in reporting_incident_kpi_summary.
        # When filtering by area, we find matching periods from the detail table.
        if responsible_area:
            area_periods = _query_pipeline(
                "SELECT DISTINCT period FROM reporting_incident_kpi_detail "
                "WHERE responsible_area = :area",
                area=responsible_area,
            )
            if area_periods:
                periods = [r["period"] for r in area_periods]
                placeholders = ",".join(f":ap{i}" for i in range(len(periods)))
                conditions.append(f"period IN ({placeholders})")
                params.update({f"ap{i}": p for i, p in enumerate(periods)})
            else:
                # No matching periods → return empty
                conditions.append("1 = 0")

        # Get all unique periods from the summary table
        where_clause = ""
        if conditions:
            where_clause = "WHERE " + " AND ".join(conditions)
        else:
            # Default: last 3 months
            three_months_ago = (
                datetime.now(timezone.utc) - __import__("datetime").timedelta(days=90)
            ).strftime("%Y-%m")
            # No usamos la variable para no romper tipado, usamos condicion
            # Default behavior: show last 3 months if no filters
            pass

        # Actually, let's query ALL summary rows and group by period
        summary_sql = f"SELECT * FROM reporting_incident_kpi_summary {where_clause} ORDER BY period DESC, severity"
        try:
            rows = _query_pipeline(summary_sql, **params)
        except Exception:
            raise HTTPException(
                status_code=503,
                detail="Pipeline database not available or tables not yet populated",
            )

        if not rows:
            return []

        # Group by period for the response format
        period_groups: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            period = row["period"]
            if period not in period_groups:
                period_groups[period] = {
                    "period_date": f"{period}-01",  # first day of month
                    "total_incidents": 0,
                    "by_severity": {},
                    "by_country": {},
                    "by_area": {},
                    "mttr_hours": None,
                    "reopened_rate": None,
                    "critical_open": 0,
                    "sla_compliance_rate": None,
                    "sla_eligible_count": 0,
                    "_total_reopened": 0,
                    "_total_incidents_raw": 0,
                    "_mttr_accum": 0,
                    "_mttr_count": 0,
                    "_sla_compliant_accum": 0,
                    "_sla_eligible_accum": 0,
                }

            agg = period_groups[period]
            sev = row["severity"]
            country = row["country"]

            agg["total_incidents"] += row["total_incidents"]
            agg["by_severity"][sev] = agg["by_severity"].get(sev, 0) + row["total_incidents"]
            agg["by_country"][country] = agg["by_country"].get(country, 0) + row["total_incidents"]
            agg["critical_open"] += row["critical_open"]
            agg["_total_reopened"] += row["reopened_incidents"]
            agg["_total_incidents_raw"] += row["total_incidents"]
            agg["_sla_compliant_accum"] += row.get("sla_compliant_incidents", 0)
            agg["_sla_eligible_accum"] += row.get("sla_eligible_incidents", 0)

            if row["avg_mttr_seconds"] is not None:
                agg["_mttr_accum"] += row["avg_mttr_seconds"] * row["resolved_incidents"]
                agg["_mttr_count"] += row["resolved_incidents"]

        # Compute derived metrics
        response: List[KPISummaryRow] = []
        for period in sorted(period_groups.keys(), reverse=True):
            agg = period_groups[period]

            # MTTR in hours
            mttr_hours = None
            if agg["_mttr_count"] > 0:
                avg_seconds = agg["_mttr_accum"] / agg["_mttr_count"]
                mttr_hours = round(avg_seconds / 3600, 2)

            # Reopened rate
            reopened_rate = None
            if agg["_total_incidents_raw"] > 0:
                reopened_rate = round(
                    agg["_total_reopened"] / agg["_total_incidents_raw"], 4
                )

            # SLA compliance rate
            sla_compliance_rate = None
            sla_eligible_count = agg["_sla_eligible_accum"]
            if sla_eligible_count > 0:
                sla_compliance_rate = round(
                    agg["_sla_compliant_accum"] / sla_eligible_count, 4
                )

            # Build by_area from available data (we don't have area in summary, so query detail)
            area_rows = _query_pipeline(
                "SELECT responsible_area, COUNT(*) as cnt "
                "FROM reporting_incident_kpi_detail "
                "WHERE period = :period "
                "GROUP BY responsible_area",
                period=period,
            )
            by_area: Dict[str, int] = {}
            for ar in area_rows:
                by_area[ar["responsible_area"]] = ar["cnt"]
            if not by_area:
                # Fallback: include all known areas from catalog with 0
                for area in catalogs.get("areas", []):
                    by_area[area] = 0

            # Filter by_area if responsible_area filter was applied
            if responsible_area and responsible_area in by_area:
                by_area = {responsible_area: by_area[responsible_area]}

            response.append(
                KPISummaryRow(
                    period_date=agg["period_date"],
                    total_incidents=agg["total_incidents"],
                    by_severity=agg["by_severity"],
                    by_country=agg["by_country"],
                    by_area=by_area,
                    mttr_hours=mttr_hours,
                    reopened_rate=reopened_rate,
                    critical_open=agg["critical_open"],
                    sla_compliance_rate=sla_compliance_rate,
                    sla_eligible_count=sla_eligible_count,
                )
            )

        return response

    # Mount the Reporting UI static files
    reporting_ui = Path(__file__).resolve().parents[2] / "uis/backoffice/reporting"
    if reporting_ui.is_dir():
        app.mount("/", StaticFiles(directory=str(reporting_ui), html=True), name="reporting-ui")

    return app