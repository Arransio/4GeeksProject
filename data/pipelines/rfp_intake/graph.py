"""Orquestador del pipeline de admisión de RFPs (Hito 9, Parte 1).

Coordina el flujo completo:
  1. Converter:  PDF → Texto plano
  2. Readability: Métricas de legibilidad
  3. Classifier:  ¿Es RFP válida? (2/3 criterios)
     ├── NO → descartado (fin)
     └── SÍ →
  4. Workers:     Análisis por departamento (revenue, clinical, compliance)
  5. Compliance:  Reglas de compliance (PHI, BAA/DPA, capacidad)
  6. Synthesizer: Resumen ejecutivo para Revenue Cycle
  7. Router:      Artifact de handoff para Parte 2

El pipeline está diseñado para ejecutarse tanto en Celery (async)
como en llamada directa (sync) para tests.
"""

from __future__ import annotations

import json
import logging
from typing import Dict, Optional

from services.rfp_intake.models import (
    Ticket, RFPMetadata, PipelineResult,
)

from .converter import pdf_to_text, count_words
from .readability import compute_readability
from .classifier import classify_document, extract_metadata
from .workers import run_all_workers
from .compliance_checker import check_compliance
from .synthesizer import synthesize
from .router import build_handoff_artifact

LOGGER = logging.getLogger("healthcore.rfp_intake.graph")


def run_rfp_pipeline(
    ticket: Ticket,
    pdf_path: str,
    store: Optional["RFPStore"] = None,  # type: ignore
    update_status: bool = True,
) -> PipelineResult:
    """Ejecuta el pipeline completo de RFP Intake.

    Args:
        ticket: Ticket a procesar (debe tener ticket_id y rfp_id).
        pdf_path: Ruta al archivo PDF.
        store: Opcional. RFPStore para persistir resultados parciales.
        update_status: Si store está presente, actualiza status en DB.

    Returns:
        PipelineResult con todos los resultados del análisis.
    """
    # ── 1. Converter ───────────────────────────────────────────────────
    LOGGER.info("[%s] Step 1/7: Converting PDF to text...", ticket.ticket_id)
    try:
        markdown_text = pdf_to_text(pdf_path)
    except (FileNotFoundError, ValueError) as exc:
        if store and update_status:
            store.update_ticket_status(
                ticket_id=ticket.ticket_id,
                status="descartado",
                error_message=str(exc),
            )
        return PipelineResult(
            ticket=Ticket(
                ticket_id=ticket.ticket_id,
                rfp_id=ticket.rfp_id,
                status="descartado",
                error_message=str(exc),
            )
        )

    word_count = count_words(markdown_text)
    LOGGER.info("[%s] Texto extraído: %d palabras", ticket.ticket_id, word_count)

    # ── 2. Readability ─────────────────────────────────────────────────
    LOGGER.info("[%s] Step 2/7: Computing readability...", ticket.ticket_id)
    readability_scores = compute_readability(markdown_text)

    # ── 3. Classifier ──────────────────────────────────────────────────
    LOGGER.info("[%s] Step 3/7: Classifying document...", ticket.ticket_id)
    es_valida, classification = classify_document(markdown_text)

    if not es_valida:
        reason = classification.get("rejection_reason", "No cumple criterios de RFP")
        LOGGER.info("[%s] DOCUMENTO RECHAZADO: %s", ticket.ticket_id, reason)
        if store and update_status:
            store.update_ticket_status(
                ticket_id=ticket.ticket_id,
                status="descartado",
                rejection_reason=reason,
                classification_summary=classification,
            )
        return PipelineResult(
            ticket=Ticket(
                ticket_id=ticket.ticket_id,
                rfp_id=ticket.rfp_id,
                status="descartado",
                rejection_reason=reason,
                classification_summary=classification,
            ),
            markdown_text=markdown_text,
        )

    LOGGER.info("[%s] Documento clasificado como RFP válida ✓", ticket.ticket_id)

    # ── Extraer metadata ───────────────────────────────────────────────
    raw_metadata = extract_metadata(markdown_text)
    metadata = RFPMetadata(
        ticket_id=ticket.ticket_id,
        client_name=raw_metadata.get("client_name"),
        client_country=raw_metadata.get("client_country"),
        currency=raw_metadata.get("currency", "USD"),
        source_language="en",
        readability_flesch=readability_scores.get("flesch_reading_ease"),
        readability_dale_chall=readability_scores.get("dale_chall_score"),
        word_count=readability_scores.get("word_count"),
        budget_range_low=raw_metadata.get("budget_range_low"),
        budget_range_high=raw_metadata.get("budget_range_high"),
    )

    # ── 4. Workers ─────────────────────────────────────────────────────
    LOGGER.info("[%s] Step 4/7: Running department workers...", ticket.ticket_id)
    department_sections = run_all_workers(markdown_text)

    # ── 5. Compliance ──────────────────────────────────────────────────
    LOGGER.info("[%s] Step 5/7: Running compliance checks...", ticket.ticket_id)
    compliance_flags = check_compliance(
        markdown_text, department_sections, raw_metadata,
    )

    # ── Persistir resultados parciales ──────────────────────────────────
    if store and update_status:
        store.upsert_metadata(metadata)
        for section in department_sections:
            store.insert_section(ticket.ticket_id, section)
        for flag in compliance_flags:
            store.insert_compliance_flag(ticket.ticket_id, flag)

    # ── 6. Synthesizer ─────────────────────────────────────────────────
    LOGGER.info("[%s] Step 6/7: Synthesizing executive summary...", ticket.ticket_id)
    result = PipelineResult(
        ticket=ticket,
        metadata=metadata,
        department_sections=department_sections,
        compliance_flags=compliance_flags,
        markdown_text=markdown_text,
    )
    executive_summary = synthesize(
        ticket, metadata, department_sections, compliance_flags,
    )

    # ── 7. Router / Handoff ────────────────────────────────────────────
    LOGGER.info("[%s] Step 7/7: Building handoff artifact...", ticket.ticket_id)
    artifact = build_handoff_artifact(result, executive_summary, markdown_text)

    # Guardar artifact en classification_summary del ticket
    if store and update_status:
        store.update_ticket_status(
            ticket_id=ticket.ticket_id,
            status="analisis_completo",
            classification_summary={
                "classification": classification,
                "executive_summary": executive_summary,
                "artifact": artifact,
            },
        )

        # Refrescar el ticket del resultado desde el store
        refreshed = store.get_ticket(ticket.ticket_id)
        if refreshed:
            result.ticket = refreshed

    LOGGER.info(
        "[%s] Pipeline completo. Status: analisis_completo, %d departamentos, %d flags",
        ticket.ticket_id,
        len(department_sections),
        len(compliance_flags),
    )

    return result


def run_rfp_pipeline_sync(
    ticket_id: str,
    pdf_path: str,
    store: Optional["SQLiteRFPStore"] = None,  # type: ignore
) -> PipelineResult:
    """Versión sync del pipeline (para tests o CLI).

    Args:
        ticket_id: ID único para el ticket.
        pdf_path: Ruta al PDF.
        store: Opcional. Si no se proporciona, crea uno nuevo.

    Returns:
        PipelineResult completo.
    """
    from services.rfp_intake.db import SQLiteRFPStore

    close_store = store is None
    if store is None:
        store = SQLiteRFPStore()

    ticket = Ticket(
        ticket_id=ticket_id,
        rfp_id=f"rfp-{ticket_id}",
        raw_pdf_path=pdf_path,
    )
    try:
        store.create_ticket(ticket)
    except Exception:
        # Si ya existe, lo recuperamos
        existing = store.get_ticket(ticket_id)
        if existing:
            ticket = existing
        else:
            raise

    result = run_rfp_pipeline(ticket, pdf_path, store=store, update_status=True)
    if close_store:
        store.close()
    return result