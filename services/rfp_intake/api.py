"""FastAPI router for RFP Intake Pipeline (Parte 1 y 2 de Hito 9).

Endpoints:
  POST   /rfp/upload                    — Sube un PDF y lanza el pipeline async
  GET    /rfp/tickets                    — Lista tickets (con filtro opcional por status)
  GET    /rfp/tickets/{id}               — Obtiene resultado completo del pipeline
  POST   /rfp/tickets/{id}/reprocess     — Re-procesa un ticket descartado
  POST   /rfp/tickets/{id}/generate      — Inicia generación y evaluación (Parte 2)
  GET    /rfp/tickets/{id}/drafts        — Obtiene borradores generados (Parte 2)
  GET    /rfp/tickets/{id}/evaluations   — Obtiene evaluaciones (Parte 2)
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, UploadFile, File, Form, Query
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .db import create_rfp_store, RFPStore
from .models import Ticket, PipelineResult

LOGGER = logging.getLogger("healthcore.rfp_intake.api")

# ─── Config ───────────────────────────────────────────────────────────────────

UPLOAD_DIR = Path(os.environ.get(
    "RFP_UPLOAD_DIR",
    str(Path(__file__).resolve().parents[2] / "rfp-requests" / "uploads"),
))
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

MAX_FILE_SIZE = 50 * 1024 * 1024  # 50 MB
ALLOWED_EXTENSIONS = {".pdf"}


# ─── Response models ──────────────────────────────────────────────────────────

class TicketResponse(BaseModel):
    ticket_id: str
    rfp_id: str
    status: str
    rejection_reason: Optional[str] = None
    classification_summary: Optional[dict] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class MetadataResponse(BaseModel):
    client_name: Optional[str] = None
    client_country: Optional[str] = None
    program_type: Optional[str] = None
    covered_population: Optional[str] = None
    deadline: Optional[str] = None
    budget_range_low: Optional[float] = None
    budget_range_high: Optional[float] = None
    readability_flesch: Optional[float] = None
    word_count: Optional[int] = None
    currency: Optional[str] = None


class SectionResponse(BaseModel):
    department_id: str
    key_aspects: List[dict] = []
    contains_phi: bool = False
    summary: Optional[str] = None
    confidence: float = 0.0


class ComplianceFlagResponse(BaseModel):
    flag_type: str
    severity: str
    description: str


class PipelineResultResponse(BaseModel):
    ticket: TicketResponse
    metadata: Optional[MetadataResponse] = None
    department_sections: List[SectionResponse] = []
    compliance_flags: List[ComplianceFlagResponse] = []


class UploadResponse(BaseModel):
    ticket_id: str
    rfp_id: str
    status: str
    message: str


# ─── Router factory ───────────────────────────────────────────────────────────

def create_rfp_router(store: Optional[RFPStore] = None) -> APIRouter:
    """Crea un APIRouter con los endpoints de RFP Intake.

    Args:
        store: Instancia de RFPStore. Si no se proporciona, se crea
               automáticamente con create_rfp_store().
    """
    if store is None:
        store = create_rfp_store()

    router = APIRouter(prefix="/rfp", tags=["RFP Intake"])

    # ── POST /rfp/upload ────────────────────────────────────────────────

    @router.post("/upload", response_model=UploadResponse, status_code=202)
    async def upload_rfp(file: UploadFile = File(...)):
        """Sube un PDF de RFP y lo encola para procesamiento asíncrono.

        El pipeline se ejecuta via Celery. La respuesta inmediata contiene
        el ticket_id para hacer polling del resultado.
        """
        # Validar extensión
        ext = Path(file.filename).suffix.lower() if file.filename else ""
        if ext not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Formato no soportado: '{ext}'. Solo se aceptan PDFs.",
            )

        # Leer contenido
        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="El archivo está vacío.")
        if len(content) > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=413,
                detail=f"El archivo excede el límite de {MAX_FILE_SIZE // (1024*1024)} MB.",
            )

        # Guardar en disco
        ticket_id = Ticket.new_id()
        rfp_id = Ticket.new_id()
        safe_name = f"{ticket_id}_{file.filename or 'document.pdf'}"
        dest = UPLOAD_DIR / safe_name
        with open(dest, "wb") as f:
            f.write(content)

        # Crear ticket en DB
        ticket = Ticket(
            ticket_id=ticket_id,
            rfp_id=rfp_id,
            status="analizando",
            raw_pdf_path=str(dest),
        )
        store.create_ticket(ticket)
        LOGGER.info("RFP ticket creado: %s -> %s", ticket_id, dest)

        # Lanzar pipeline vía Celery (con fallback sync si no hay Redis/worker)
        celery_ok = False
        try:
            from services.celery_app import run_rfp_intake
            # Verificar si Redis está accesible
            import redis as _redis
            _redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
            _r = _redis.from_url(_redis_url, socket_connect_timeout=2)
            _r.ping()
            _r.close()
            run_rfp_intake.delay(ticket_id)
            celery_ok = True
            LOGGER.info("Tarea Celery encolada para ticket %s", ticket_id)
        except Exception:
            LOGGER.warning(
                "Celery no disponible para ticket %s — ejecutando sync",
                ticket_id,
            )

        if not celery_ok:
            # Fallback: ejecutar sincrónicamente
            try:
                from data.pipelines.rfp_intake.graph import run_rfp_pipeline
                ticket_obj = store.get_ticket(ticket_id)
                if ticket_obj:
                    run_rfp_pipeline(ticket_obj, str(dest), store=store, update_status=True)
            except Exception:
                LOGGER.exception("Fallback sync falló para %s", ticket_id)

        return UploadResponse(
            ticket_id=ticket_id,
            rfp_id=rfp_id,
            status="analizando",
            message="RFP recibida. El pipeline está procesando el documento.",
        )

    # ── GET /rfp/tickets ─────────────────────────────────────────────────

    @router.get("/tickets", response_model=List[TicketResponse])
    def list_tickets(
        status: Optional[str] = Query(None, regex="^(analizando|descartado|analisis_completo)$"),
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ):
        """Lista los tickets del pipeline con filtro opcional por status."""
        tickets = store.list_tickets(limit=limit, offset=offset, status=status)
        return [
            TicketResponse(
                ticket_id=t.ticket_id,
                rfp_id=t.rfp_id,
                status=t.status,
                rejection_reason=t.rejection_reason,
                classification_summary=_parse_json(t.classification_summary),
                created_at=_str(t.created_at),
                updated_at=_str(t.updated_at),
            )
            for t in tickets
        ]

    # ── GET /rfp/tickets/{ticket_id} ─────────────────────────────────────

    @router.get("/tickets/{ticket_id}", response_model=PipelineResultResponse)
    def get_ticket(ticket_id: str):
        """Obtiene el resultado completo del pipeline para un ticket."""
        result = store.get_pipeline_result(ticket_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Ticket no encontrado")

        return _result_to_response(result)

    # ── POST /rfp/tickets/{ticket_id}/reprocess ──────────────────────────

    @router.post("/tickets/{ticket_id}/reprocess", response_model=UploadResponse)
    def reprocess_ticket(ticket_id: str):
        """Re-procesa un ticket descartado.

        Cambia el status a 'analizando' y re-lanza el pipeline.
        """
        ticket = store.get_ticket(ticket_id)
        if ticket is None:
            raise HTTPException(status_code=404, detail="Ticket no encontrado")
        if ticket.status != "descartado":
            raise HTTPException(
                status_code=400,
                detail=f"Solo se pueden re-procesar tickets descartados. "
                       f"Estado actual: {ticket.status}",
            )

        store.update_ticket_status(
            ticket_id=ticket_id,
            status="analizando",
            error_message=None,
            rejection_reason=None,
            classification_summary=None,
        )

        # Lanzar pipeline vía Celery
        try:
            from services.celery_app import run_rfp_intake
            run_rfp_intake.delay(ticket_id)
        except Exception:
            LOGGER.exception("No se pudo encolar tarea Celery para reprocess %s", ticket_id)
            # Fallback: ejecutar sincrónicamente
            try:
                from data.pipelines.rfp_intake.graph import run_rfp_pipeline
                ticket_obj = store.get_ticket(ticket_id)
                if ticket_obj:
                    run_rfp_pipeline(ticket_obj, ticket_obj.raw_pdf_path, store=store, update_status=True)
            except Exception:
                LOGGER.exception("Fallback sync falló para reprocess %s", ticket_id)

        return UploadResponse(
            ticket_id=ticket_id,
            rfp_id=ticket.rfp_id,
            status="analizando",
            message="Ticket re-procesado. El pipeline está procesando el documento.",
        )

    # ── POST /rfp/tickets/{ticket_id}/generate (Parte 2) ─────────────────────

    @router.post("/tickets/{ticket_id}/generate", response_model=UploadResponse, status_code=202)
    def generate_proposal(ticket_id: str):
        """Inicia la generación y evaluación de propuestas (Parte 2).

        Requiere que el ticket esté en estado 'analisis_completo'.
        Ejecuta el pipeline de generación departamental sincrónicamente
        (en producción se encola via Celery).
        """
        ticket = store.get_ticket(ticket_id)
        if ticket is None:
            raise HTTPException(status_code=404, detail="Ticket no encontrado")
        if ticket.status not in ("analisis_completo", "generando_borrador", "en_evaluacion", "needs_human_review"):
            raise HTTPException(
                status_code=400,
                detail=f"Estado inválido para generación: '{ticket.status}'. "
                       f"Se requiere 'analisis_completo' (Parte 1 completada).",
            )

        try:
            from data.pipelines.rfp_intake.graph_part2 import run_generation_pipeline

            handoff = run_generation_pipeline(
                ticket_id=ticket_id,
                store=store,
                update_status=True,
            )

            LOGGER.info("Parte 2 completada para ticket %s: needs_review=%s, status=%s",
                        ticket_id, handoff.needs_human_review,
                        store.get_ticket(ticket_id).status if store.get_ticket(ticket_id) else "unknown")

            return UploadResponse(
                ticket_id=ticket_id,
                rfp_id=ticket.rfp_id,
                status=store.get_ticket(ticket_id).status if store.get_ticket(ticket_id) else "needs_human_review",
                message="Generación de propuesta completada.",
            )
        except Exception as exc:
            LOGGER.exception("Error en Parte 2 para ticket %s", ticket_id)
            raise HTTPException(status_code=500, detail=f"Error en generación: {str(exc)}")

    # ── GET /rfp/tickets/{ticket_id}/drafts (Parte 2) ──────────────────────

    class DraftResponse(BaseModel):
        department_id: str
        content: str
        iteration: int
        section_format: str = "markdown"
        generator_feedback: Optional[str] = None
        created_at: Optional[str] = None

    @router.get("/tickets/{ticket_id}/drafts", response_model=List[DraftResponse])
    def get_drafts(ticket_id: str):
        """Obtiene los borradores generados para un ticket (Parte 2)."""
        ticket = store.get_ticket(ticket_id)
        if ticket is None:
            raise HTTPException(status_code=404, detail="Ticket no encontrado")

        drafts = store.get_drafts(ticket_id)
        return [
            DraftResponse(
                department_id=d.department_id,
                content=d.content,
                iteration=d.iteration,
                section_format=d.section_format,
                generator_feedback=d.generator_feedback,
                created_at=_str(d.created_at),
            )
            for d in drafts
        ]

    # ── GET /rfp/tickets/{ticket_id}/evaluations (Parte 2) ─────────────────

    class EvaluationResponse(BaseModel):
        section_id: str
        readability: dict = {}
        relevance: dict = {}
        compliance: dict = {}
        overall_pass: bool = False
        feedback_for_generator: str = ""
        evaluated_at: Optional[str] = None

    @router.get("/tickets/{ticket_id}/evaluations", response_model=List[EvaluationResponse])
    def get_evaluations(ticket_id: str):
        """Obtiene las evaluaciones de borradores para un ticket (Parte 2)."""
        ticket = store.get_ticket(ticket_id)
        if ticket is None:
            raise HTTPException(status_code=404, detail="Ticket no encontrado")

        evals = store.get_evaluations(ticket_id)
        return [
            EvaluationResponse(
                section_id=e.section_id,
                readability=e.readability,
                relevance=e.relevance,
                compliance=e.compliance,
                overall_pass=e.overall_pass,
                feedback_for_generator=e.feedback_for_generator,
                evaluated_at=_str(e.evaluated_at),
            )
            for e in evals
        ]

    return router


# ─── App factory (independiente) ──────────────────────────────────────────────

def create_rfp_intake_app() -> FastAPI:
    """Crea una aplicación FastAPI standalone para el servicio de RFP Intake.

    Para montar en la app existente de reporting, usa create_rfp_router()
    y haz app.include_router(router).
    """
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware

    static_dir = Path(__file__).resolve().parents[2] / "uis/backoffice/rfp_intake"

    app = FastAPI(
        title="HealthCore RFP Intake",
        version="1.0.0",
        description="Pipeline de admisión de RFPs (Hito 9)",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Montar router API bajo /rfp
    router = create_rfp_router()
    app.include_router(router)

    # Servir backoffice UI desde la raíz (StaticFiles con html=True para SPA-like)
    app.mount(
        "/",
        StaticFiles(directory=str(static_dir), html=True),
        name="rfp_backoffice",
    )

    return app


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _parse_json(val: Any) -> Optional[dict]:
    """Parsea un string JSON a dict, o pasa through si ya es dict."""
    if val is None:
        return None
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        try:
            return json.loads(val)
        except (json.JSONDecodeError, TypeError):
            return None
    return None


def _str(val: Any) -> Optional[str]:
    """Convierte un datetime a string ISO."""
    if val is None:
        return None
    if isinstance(val, str):
        return val
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


def _result_to_response(result: PipelineResult) -> PipelineResultResponse:
    """Convierte un PipelineResult a su modelo Pydantic de respuesta."""
    ticket = result.ticket
    return PipelineResultResponse(
        ticket=TicketResponse(
            ticket_id=ticket.ticket_id,
            rfp_id=ticket.rfp_id,
            status=ticket.status,
            rejection_reason=ticket.rejection_reason,
            classification_summary=_parse_json(ticket.classification_summary),
            created_at=_str(ticket.created_at),
            updated_at=_str(ticket.updated_at),
        ),
        metadata=MetadataResponse(
            client_name=result.metadata.client_name,
            client_country=result.metadata.client_country,
            program_type=result.metadata.program_type,
            covered_population=result.metadata.covered_population,
            deadline=_str(result.metadata.deadline),
            budget_range_low=result.metadata.budget_range_low,
            budget_range_high=result.metadata.budget_range_high,
            readability_flesch=result.metadata.readability_flesch,
            word_count=result.metadata.word_count,
            currency=result.metadata.currency,
        ) if result.metadata else None,
        department_sections=[
            SectionResponse(
                department_id=s.department_id,
                key_aspects=s.key_aspects,
                contains_phi=s.contains_phi,
                summary=s.summary,
                confidence=s.confidence,
            )
            for s in result.department_sections
        ],
        compliance_flags=[
            ComplianceFlagResponse(
                flag_type=f.flag_type,
                severity=f.severity,
                description=f.description,
            )
            for f in result.compliance_flags
        ],
    )