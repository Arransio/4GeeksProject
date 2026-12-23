#!/usr/bin/env python3
"""E2E reproducible demo: RFP Intake Partes 1→2→3 con aprobaciones simuladas.

Flujo completo:
  1. Procesa un PDF de RFP real mediante el pipeline (Parte 1)
  2. Genera borradores departamentales (Parte 2)
  3. Inicia el pipeline de aprobación humana (Parte 3)
  4. Simula la aprobación de cada departamento vía API
  5. Reanuda el pipeline para detectar conflictos y generar documento final
  6. Muestra el documento final generado

Uso:
    python3 scripts/e2e_approval_pipeline.py [--host HOST] [--port PORT]
    python3 scripts/e2e_approval_pipeline.py --direct   # Sin servidor, usa SQLite directo

Requisitos:
    - Servicio RFP Intake corriendo en host:port (o usar --direct)
    - PDF de muestra en rfp-requests/healthcore/healthcore-request-1.pdf

Ejemplo:
    # Terminal 1: Iniciar servicio
    PYTHONPATH=. python3 -m services.rfp_intake &

    # Terminal 2: Ejecutar demo
    python3 scripts/e2e_approval_pipeline.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime, timezone

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = PROJECT_ROOT / "rfp-requests" / "healthcore"

# Colores para terminal
GREEN = "\033[92m"
YELLOW = "\033[93m"
CYAN = "\033[96m"
RED = "\033[91m"
BOLD = "\033[1m"
RESET = "\033[0m"


def _url(base: str, path: str) -> str:
    return f"{base.rstrip('/')}{path}"


def _req(url: str, method: str = "GET", data: bytes | None = None,
         content_type: str | None = None) -> dict:
    req = urllib.request.Request(url, data=data, method=method)
    if content_type:
        req.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        return {"error": f"HTTP {e.code}: {body[:500]}"}
    except Exception as e:
        return {"error": str(e)}


def _upload(base: str, file_path: Path) -> dict:
    """Upload a PDF file using multipart/form-data."""
    boundary = "----E2EBoundary" + hex(int(time.time() * 1e6))

    body_parts = []
    body_parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
        f"Content-Type: application/pdf\r\n\r\n"
    )
    body_parts = [body_parts[0].encode("utf-8"), file_path.read_bytes(),
                  f"\r\n--{boundary}--\r\n".encode("utf-8")]
    body = b"".join(body_parts)

    url = _url(base, "/rfp/upload")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")

    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        return {"error": f"Upload HTTP {e.code}: {err_body[:300]}"}
    except Exception as e:
        return {"error": str(e)}


def _wait_for_status(base: str, ticket_id: str, expected_statuses: list,
                     max_wait: int = 120, poll_interval: int = 2) -> dict:
    """Poll GET /rfp/tickets/{id} until status is in expected_statuses."""
    url = _url(base, f"/rfp/tickets/{ticket_id}")
    waited = 0
    while waited < max_wait:
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                status = data.get("ticket", {}).get("status", "")
                if status in expected_statuses:
                    return data
        except Exception:
            pass
        time.sleep(poll_interval)
        waited += poll_interval
    return {"ticket": {"status": "timeout", "ticket_id": ticket_id}}


def step(msg: str):
    print(f"\n{BOLD}{CYAN}═══ {msg} ═══{RESET}")


def ok(msg: str):
    print(f"  {GREEN}✓{RESET} {msg}")


def info(msg: str):
    print(f"  {YELLOW}ℹ{RESET} {msg}")


def warn(msg: str):
    print(f"  {RED}⚠{RESET} {msg}")


# ═══════════════════════════════════════════════════════════════════════════════
# Modo directo (sin servidor)
# ═══════════════════════════════════════════════════════════════════════════════

def run_direct():
    """Ejecuta el pipeline completo sin servidor HTTP, usando SQLite directo."""
    sys.path.insert(0, str(PROJECT_ROOT))

    from services.rfp_intake.db import SQLiteRFPStore
    from services.rfp_intake.models import Ticket, DEPARTMENTS_PART2, APPROVERS, ARBITER_NAME
    from data.pipelines.rfp_intake.graph import run_rfp_pipeline_sync
    from data.pipelines.rfp_intake.graph_part2 import run_generation_pipeline
    from data.pipelines.rfp_intake.graph_part3 import (
        run_approval_pipeline, process_approval_response, resume_approval_pipeline
    )

    ticket_id = f"e2e-direct-{datetime.now(timezone.utc).strftime('%H%M%S')}"
    pdf_path = str(SAMPLE_DIR / "healthcore-request-1.pdf")
    db_path = str(PROJECT_ROOT / "e2e_approval_demo.sqlite3")

    print(f"  DB: {db_path}")
    print(f"  PDF: {pdf_path}")
    print(f"  Ticket: {ticket_id}")

    store = SQLiteRFPStore(db_path)

    try:
        # ── Parte 1 ──────────────────────────────────────────────────────────
        step("Parte 1: Análisis de RFP")
        result = run_rfp_pipeline_sync(ticket_id, pdf_path, store=store)
        status = result.ticket.status
        ok(f"Ticket status: {status}")
        assert status == "analisis_completo", f"Esperado analisis_completo, obtenido {status}"
        ok(f"Cliente: {result.metadata.client_name}")
        ok(f"País: {result.metadata.client_country}")
        ok(f"Presupuesto: ${result.metadata.budget_range_low} - ${result.metadata.budget_range_high}")
        ok(f"Departamentos: {len(result.department_sections)}")

        # ── Parte 2 ──────────────────────────────────────────────────────────
        step("Parte 2: Generación de borradores departamentales")
        handoff = run_generation_pipeline(ticket_id, store=store, update_status=True)
        ticket = store.get_ticket(ticket_id)
        ok(f"Ticket status: {ticket.status}")
        ok(f"Needs human review: {handoff.needs_human_review}")

        drafts = store.get_drafts(ticket_id)
        info(f"Borradores generados: {len(drafts)}")
        for d in drafts:
            info(f"  {d.department_id}: iteración {d.iteration}, {len(d.content)} chars")

        # ── Parte 3: Iniciar aprobación ─────────────────────────────────────
        step("Parte 3: Iniciar pipeline de aprobación")
        state = run_approval_pipeline(ticket_id, store=store, update_status=True)
        ticket = store.get_ticket(ticket_id)
        ok(f"Ticket status: {ticket.status}")
        requests = store.get_approval_requests(ticket_id)
        info(f"Solicitudes de aprobación creadas: {len(requests)}")
        for r in requests:
            info(f"  {r.department_id} → {r.approver_name} (status: {r.status})")

        # ── Parte 3: Aprobar cada departamento ──────────────────────────────
        step("Parte 3: Aprobación simulada por departamento")

        for dept in DEPARTMENTS_PART2:
            approver = APPROVERS.get(dept, ARBITER_NAME)
            info(f"Aprobando {dept} por {approver}...")
            state = process_approval_response(
                ticket_id, dept, "approved",
                response_note=f"Aprobado por {approver} — Sin objeciones",
                store=store,
            )
            dept_status = state.department_status.get(dept)
            ok(f"{dept}: {dept_status}")

        # ── Parte 3: Reanudar y finalizar ──────────────────────────────────
        step("Parte 3: Reanudar pipeline y generar documento final")
        state = resume_approval_pipeline(ticket_id, store=store, update_status=True)
        ticket = store.get_ticket(ticket_id)
        ok(f"Ticket status: {ticket.status}")
        ok(f"Stage final: {state.current_stage}")
        ok(f"Iteraciones: {state.iteration_count}")
        info(f"Conflictos detectados: {len(state.conflicts)}")
        if state.conflicts:
            for c in state.conflicts:
                info(f"  {c.get('conflict_type')}: resuelto por {c.get('resolved_by')}")

        # ── Documento final ────────────────────────────────────────────────
        step("Documento Final")
        doc = store.get_final_document(ticket_id)
        if doc:
            ok(f"Documento generado: {len(doc.content)} caracteres")
            ok(f"Aprobaciones: {len(doc.approved_by)}")
            print(f"\n{BOLD}--- Documento Final (primeros 1500 chars) ---{RESET}")
            print(doc.content[:1500])
            print(f"\n... (truncado, total {len(doc.content)} chars)")
        else:
            warn("No se generó documento final")

        # ── Trazabilidad ──────────────────────────────────────────────────
        step("Trazabilidad")
        entries = store.get_trazabilidad(ticket_id)
        ok(f"{len(entries)} eventos registrados")
        for e in entries:
            info(f"  {e.node_id:40s} | {e.agent:30s} | {e.output_summary[:60]}")

    finally:
        store.close()
        # Limpiar DB de demo
        if os.path.exists(db_path):
            os.remove(db_path)
            info(f"\nDB temporal eliminada: {db_path}")

    print(f"\n{BOLD}{GREEN}✅ Demo E2E completada exitosamente{RESET}")


# ═══════════════════════════════════════════════════════════════════════════════
# Modo API (con servidor HTTP)
# ═══════════════════════════════════════════════════════════════════════════════

def run_api(base: str):
    """Ejecuta el pipeline completo via API REST."""
    pdf_path = SAMPLE_DIR / "healthcore-request-1.pdf"
    if not pdf_path.exists():
        print(f"{RED}❌ PDF no encontrado: {pdf_path}{RESET}")
        sys.exit(1)

    # ── 1. Subir RFP ────────────────────────────────────────────────────────
    step("Parte 1: Subir RFP y esperar análisis")
    print(f"  Subiendo {pdf_path.name}...", end=" ", flush=True)
    upload = _upload(base, pdf_path)
    ticket_id = upload.get("ticket_id", "")
    if not ticket_id:
        warn(f"Error en upload: {upload.get('error', 'unknown')}")
        sys.exit(1)
    ok(f"ticket_id={ticket_id}")

    result = _wait_for_status(base, ticket_id, ["analisis_completo", "descartado"])
    status = result.get("ticket", {}).get("status", "unknown")
    ok(f"Status: {status}")
    meta = result.get("metadata", {})
    if meta:
        ok(f"Cliente: {meta.get('client_name')}")
        ok(f"País: {meta.get('client_country')}")

    # ── 2. Generar borradores (Parte 2) ─────────────────────────────────────
    step("Parte 2: Generar borradores departamentales")
    resp = _req(_url(base, f"/rfp/tickets/{ticket_id}/generate"), method="POST")
    ok(f"Status: {resp.get('status', 'unknown')}")

    # Obtener drafts
    drafts = _req(_url(base, f"/rfp/tickets/{ticket_id}/drafts"))
    if isinstance(drafts, list):
        info(f"Borradores: {len(drafts)}")
        for d in drafts:
            info(f"  {d.get('department_id')}: iteración {d.get('iteration')}, "
                 f"{len(d.get('content', ''))} chars")
    else:
        warn(f"No se pudieron obtener drafts: {drafts.get('error', 'unknown')}")

    # ── 3. Iniciar aprobación (Parte 3) ─────────────────────────────────────
    step("Parte 3: Iniciar pipeline de aprobación")
    resp = _req(_url(base, f"/rfp/tickets/{ticket_id}/approval"), method="POST")
    ok(f"Stage: {resp.get('stage', 'unknown')}")
    ok(f"Pending approvals: {resp.get('pending_approvals', 0)}")

    # ── 4. Aprobar cada departamento ────────────────────────────────────────
    step("Parte 3: Aprobaciones simuladas")

    approvers = {"revenue": "Tom Callahan", "clinical": "Dr. Marcus Reid",
                 "compliance": "Claire Whitfield"}

    for dept, name in approvers.items():
        info(f"Aprobando {dept} por {name}...")
        body = json.dumps({
            "status": "approved",
            "response_note": f"Aprobado por {name} — Sin objeciones",
        }).encode("utf-8")
        resp = _req(
            _url(base, f"/rfp/tickets/{ticket_id}/approval/{dept}"),
            method="POST", data=body, content_type="application/json",
        )
        dept_status = resp.get("department_status", {}).get(dept, "unknown")
        ok(f"{dept}: {dept_status}")

    # ── 5. Reanudar pipeline ────────────────────────────────────────────────
    step("Parte 3: Reanudar y finalizar")
    resp = _req(_url(base, f"/rfp/tickets/{ticket_id}/resume"), method="POST")
    ok(f"Stage: {resp.get('stage', 'unknown')}")
    ok(f"Ticket status: {resp.get('status', 'unknown')}")
    ok(f"Conflictos: {resp.get('conflicts', 0)}")

    # ── 6. Obtener documento final ──────────────────────────────────────────
    step("Documento Final")
    doc = _req(_url(base, f"/rfp/tickets/{ticket_id}/final-document"))
    if "error" not in doc:
        content = doc.get("content", "")
        ok(f"Documento generado: {len(content)} caracteres")
        ok(f"Aprobaciones: {len(doc.get('approved_by', []))}")
        print(f"\n{BOLD}--- Documento Final (primeros 1500 chars) ---{RESET}")
        print(content[:1500])
        print(f"\n... (truncado, total {len(content)} chars)")
    else:
        warn(f"Error obteniendo documento: {doc.get('error', 'unknown')}")

    # ── 7. Trazabilidad ─────────────────────────────────────────────────────
    step("Trazabilidad")
    trazabilidad = _req(_url(base, f"/rfp/tickets/{ticket_id}/trazabilidad"))
    if isinstance(trazabilidad, list):
        ok(f"{len(trazabilidad)} eventos registrados")
        for e in trazabilidad:
            info(f"  {e.get('node_id', ''):40s} | {e.get('agent', ''):30s} | "
                 f"{e.get('output_summary', '')[:60]}")
    else:
        warn(f"Error obteniendo trazabilidad: {trazabilidad.get('error', 'unknown')}")

    # ── 8. Conflictos ───────────────────────────────────────────────────────
    step("Conflictos")
    conflicts = _req(_url(base, f"/rfp/tickets/{ticket_id}/conflicts"))
    if isinstance(conflicts, list):
        ok(f"{len(conflicts)} conflictos registrados")
        for c in conflicts:
            info(f"  {c.get('conflict_type')}: resuelto por {c.get('resolved_by')}")
    else:
        ok("Sin conflictos")

    print(f"\n{BOLD}{GREEN}✅ Demo E2E completada exitosamente{RESET}")


# ═══════════════════════════════════════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="E2E demo del pipeline RFP Intake (Partes 1→2→3)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host del servicio API")
    parser.add_argument("--port", type=int, default=8777, help="Puerto del servicio API")
    parser.add_argument("--direct", action="store_true",
                       help="Modo directo (sin servidor HTTP, usa SQLite)")
    args = parser.parse_args()

    if args.direct:
        run_direct()
    else:
        base = f"http://{args.host}:{args.port}"
        run_api(base)