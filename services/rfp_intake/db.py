"""
DB layer for rfp_intake.

Sigue el mismo patrón de SupabaseTelemetryStore / LocalTelemetryStore
que services/telemetry/api.py. Proporciona dos implementaciones:

  - SQLiteRFPStore: para desarrollo local
  - SupabaseRFPStore: para producción (PostgREST)

El store se configura automáticamente desde las variables de entorno
SUPABASE_URL y SUPABASE_SERVICE_ROLE_KEY. Si faltan, usa SQLite.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.request import Request as URLRequest, urlopen
from urllib.error import HTTPError, URLError

from .models import Ticket, RFPMetadata, DepartmentSection, ComplianceFlag, PipelineResult

LOGGER = logging.getLogger("healthcore.rfp_intake.db")


# ─── Helpers de serialización ─────────────────────────────────────────────────

def _serialize(val: Any) -> Any:
    if isinstance(val, (date, datetime)):
        return val.isoformat()
    return val


def _deserialize_ticket(row: dict) -> Ticket:
    return Ticket(
        ticket_id=row["ticket_id"],
        rfp_id=row["rfp_id"],
        status=row["status"],
        raw_pdf_path=row.get("raw_pdf_path", ""),
        error_message=row.get("error_message"),
        rejection_reason=row.get("rejection_reason"),
        classification_summary=(
            json.loads(row["classification_summary"])
            if row.get("classification_summary") and isinstance(row["classification_summary"], str)
            else row.get("classification_summary")
        ),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
    )


def _deserialize_metadata(row: dict) -> RFPMetadata:
    return RFPMetadata(
        ticket_id=row["ticket_id"],
        client_name=row.get("client_name"),
        client_country=row.get("client_country"),
        program_type=row.get("program_type"),
        covered_population=row.get("covered_population"),
        deadline=(
            date.fromisoformat(row["deadline"]) if row.get("deadline") else None
        ),
        budget_range_low=row.get("budget_range_low"),
        budget_range_high=row.get("budget_range_high"),
        currency=row.get("currency", "USD"),
        source_language=row.get("source_language", "en"),
        readability_flesch=row.get("readability_flesch"),
        readability_dale_chall=row.get("readability_dale_chall"),
        word_count=row.get("word_count"),
        extracted_at=row.get("extracted_at"),
    )


def _deserialize_section(row: dict) -> DepartmentSection:
    return DepartmentSection(
        department_id=row["department_id"],
        key_aspects=(
            json.loads(row["key_aspects"])
            if isinstance(row.get("key_aspects"), str)
            else row.get("key_aspects", [])
        ),
        contains_phi=bool(row.get("contains_phi", False)),
        summary=row.get("summary"),
        confidence=float(row.get("confidence", 0.0)),
        created_at=row.get("created_at"),
    )


def _deserialize_flag(row: dict) -> ComplianceFlag:
    return ComplianceFlag(
        flag_type=row["flag_type"],
        severity=row.get("severity", "warning"),
        description=row.get("description", ""),
    )


# ─── Interfaz común ───────────────────────────────────────────────────────────

class RFPStore:
    """Interfaz abstracta para el store de RFP."""

    def create_ticket(self, ticket: Ticket) -> Ticket:
        raise NotImplementedError

    def get_ticket(self, ticket_id: str) -> Optional[Ticket]:
        raise NotImplementedError

    def update_ticket_status(self, ticket_id: str, status: str,
                             error_message: Optional[str] = None,
                             rejection_reason: Optional[str] = None,
                             classification_summary: Optional[dict] = None) -> None:
        raise NotImplementedError

    def upsert_metadata(self, metadata: RFPMetadata) -> None:
        raise NotImplementedError

    def insert_section(self, ticket_id: str, section: DepartmentSection) -> None:
        raise NotImplementedError

    def insert_compliance_flag(self, ticket_id: str, flag: ComplianceFlag) -> None:
        raise NotImplementedError

    def get_pipeline_result(self, ticket_id: str) -> Optional[PipelineResult]:
        raise NotImplementedError

    def list_tickets(self, limit: int = 50, offset: int = 0,
                     status: Optional[str] = None) -> List[Ticket]:
        raise NotImplementedError

    # ── Parte 2: Drafts ───────────────────────────────────────────────────

    def insert_draft(self, ticket_id: str, draft: "Draft") -> None:
        raise NotImplementedError

    def get_drafts(self, ticket_id: str) -> List["Draft"]:
        raise NotImplementedError

    # ── Parte 2: Evaluation Results ─────────────────────────────────────────

    def insert_evaluation(self, ticket_id: str, evaluation: "EvaluationResult") -> None:
        raise NotImplementedError

    def get_evaluations(self, ticket_id: str) -> List["EvaluationResult"]:
        raise NotImplementedError

    # ── Parte 3: Approval Requests ────────────────────────────────────────

    def insert_approval_request(self, ticket_id: str, request: "ApprovalRequest") -> None:
        raise NotImplementedError

    def get_approval_requests(self, ticket_id: str) -> List["ApprovalRequest"]:
        raise NotImplementedError

    def update_approval_status(self, ticket_id: str, department_id: str,
                                status: str, response_note: Optional[str] = None) -> None:
        raise NotImplementedError

    # ── Parte 3: Part3State (checkpointer) ─────────────────────────────────

    def save_part3_state(self, ticket_id: str, state: "Part3State") -> None:
        raise NotImplementedError

    def get_part3_state(self, ticket_id: str) -> Optional["Part3State"]:
        raise NotImplementedError

    # ── Parte 3: Trazabilidad ──────────────────────────────────────────────

    def insert_trazabilidad(self, ticket_id: str, entry: "TrazabilidadEntry") -> None:
        raise NotImplementedError

    def get_trazabilidad(self, ticket_id: str) -> List["TrazabilidadEntry"]:
        raise NotImplementedError

    # ── Parte 3: Conflict ──────────────────────────────────────────────────

    def insert_conflict(self, ticket_id: str, conflict: "ConflictRecord") -> None:
        raise NotImplementedError

    def get_conflicts(self, ticket_id: str) -> List["ConflictRecord"]:
        raise NotImplementedError

    # ── Parte 3: Final Document ────────────────────────────────────────────

    def save_final_document(self, ticket_id: str, document: "FinalDocument") -> None:
        raise NotImplementedError

    def get_final_document(self, ticket_id: str) -> Optional["FinalDocument"]:
        raise NotImplementedError

    def close(self) -> None:
        pass


# ─── SQLite (local dev) ───────────────────────────────────────────────────────

class SQLiteRFPStore(RFPStore):
    """SQLite store para desarrollo local.

    Esquema refleja exactamente supabase/migrations/202612220001_create_rfp_tables.sql
    """

    def __init__(self, database_path: str = "rfp_intake.sqlite3") -> None:
        self._connection = sqlite3.connect(database_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._create_schema()

    def _create_schema(self) -> None:
        with self._lock:
            c = self._connection
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_tickets ("
                "  ticket_id TEXT PRIMARY KEY,"
                "  rfp_id TEXT NOT NULL UNIQUE,"
                "  status TEXT NOT NULL DEFAULT 'analizando',"
                "  raw_pdf_path TEXT NOT NULL,"
                "  error_message TEXT,"
                "  rejection_reason TEXT,"
                "  classification_summary TEXT,"
                "  created_at TEXT NOT NULL DEFAULT (datetime('now')),"
                "  updated_at TEXT NOT NULL DEFAULT (datetime('now'))"
                ")"
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_metadata ("
                "  ticket_id TEXT PRIMARY KEY REFERENCES rfp_tickets(ticket_id),"
                "  client_name TEXT,"
                "  client_country TEXT,"
                "  program_type TEXT,"
                "  covered_population TEXT,"
                "  deadline TEXT,"
                "  budget_range_low REAL,"
                "  budget_range_high REAL,"
                "  currency TEXT DEFAULT 'USD',"
                "  source_language TEXT DEFAULT 'en',"
                "  readability_flesch REAL,"
                "  readability_dale_chall REAL,"
                "  word_count INTEGER,"
                "  extracted_at TEXT NOT NULL DEFAULT (datetime('now'))"
                ")"
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_department_sections ("
                "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "  ticket_id TEXT NOT NULL REFERENCES rfp_tickets(ticket_id),"
                "  department_id TEXT NOT NULL,"
                "  key_aspects TEXT NOT NULL DEFAULT '[]',"
                "  contains_phi INTEGER NOT NULL DEFAULT 0,"
                "  summary TEXT,"
                "  confidence REAL DEFAULT 0.0,"
                "  created_at TEXT NOT NULL DEFAULT (datetime('now'))"
                ")"
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_compliance_flags ("
                "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "  ticket_id TEXT NOT NULL REFERENCES rfp_tickets(ticket_id),"
                "  flag_type TEXT NOT NULL,"
                "  severity TEXT NOT NULL DEFAULT 'warning',"
                "  description TEXT NOT NULL,"
                "  detected_at TEXT NOT NULL DEFAULT (datetime('now'))"
                ")"
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_dlq ("
                "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "  ticket_id TEXT NOT NULL,"
                "  pipeline_stage TEXT NOT NULL,"
                "  error_message TEXT NOT NULL,"
                "  error_detail TEXT,"
                "  failed_at TEXT NOT NULL DEFAULT (datetime('now'))"
                ")"
            )
            # ── Parte 2: Drafts ──────────────────────────────────────────────
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_drafts ("
                "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "  ticket_id TEXT NOT NULL REFERENCES rfp_tickets(ticket_id),"
                "  department_id TEXT NOT NULL,"
                "  content TEXT NOT NULL,"
                "  iteration INTEGER NOT NULL DEFAULT 0,"
                "  section_format TEXT NOT NULL DEFAULT 'markdown',"
                "  generator_feedback TEXT,"
                "  created_at TEXT NOT NULL DEFAULT (datetime('now'))"
                ")"
            )
            # ── Parte 2: Evaluation Results ──────────────────────────────────
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_evaluations ("
                "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "  ticket_id TEXT NOT NULL REFERENCES rfp_tickets(ticket_id),"
                "  section_id TEXT NOT NULL,"
                "  overall_pass INTEGER NOT NULL DEFAULT 0,"
                "  readability_pass INTEGER NOT NULL DEFAULT 0,"
                "  readability_score REAL DEFAULT 0.0,"
                "  readability_details TEXT,"
                "  relevance_pass INTEGER NOT NULL DEFAULT 0,"
                "  relevance_missing_aspects TEXT,"
                "  compliance_pass INTEGER NOT NULL DEFAULT 0,"
                "  compliance_rule_ids TEXT,"
                "  compliance_violations TEXT,"
                "  feedback_for_generator TEXT,"
                "  evaluated_at TEXT NOT NULL DEFAULT (datetime('now'))"
                ")"
            )
            indexes = [r["name"] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()]
            if "idx_rfp_tickets_status" not in indexes:
                c.execute("CREATE INDEX idx_rfp_tickets_status ON rfp_tickets (status)")
            if "idx_rfp_sections_ticket" not in indexes:
                c.execute("CREATE INDEX idx_rfp_sections_ticket ON rfp_department_sections (ticket_id)")
            if "idx_rfp_flags_ticket" not in indexes:
                c.execute("CREATE INDEX idx_rfp_flags_ticket ON rfp_compliance_flags (ticket_id)")
            if "idx_rfp_drafts_ticket" not in indexes:
                c.execute("CREATE INDEX idx_rfp_drafts_ticket ON rfp_drafts (ticket_id, department_id)")
            if "idx_rfp_evaluations_ticket" not in indexes:
                c.execute("CREATE INDEX idx_rfp_evaluations_ticket ON rfp_evaluations (ticket_id, section_id)")

            # ── Parte 3: Approval Requests ─────────────────────────────────
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_approval_requests ("
                "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "  ticket_id TEXT NOT NULL REFERENCES rfp_tickets(ticket_id),"
                "  department_id TEXT NOT NULL,"
                "  draft_content TEXT NOT NULL,"
                "  iteration INTEGER NOT NULL DEFAULT 0,"
                "  approver_name TEXT NOT NULL,"
                "  status TEXT NOT NULL DEFAULT 'pending',"
                "  response_note TEXT,"
                "  reviewed_at TEXT,"
                "  created_at TEXT NOT NULL DEFAULT (datetime('now'))"
                ")"
            )
            # ── Parte 3: Part3 State (checkpointer) ────────────────────────
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_part3_state ("
                "  ticket_id TEXT PRIMARY KEY REFERENCES rfp_tickets(ticket_id),"
                "  state_json TEXT NOT NULL,"
                "  created_at TEXT NOT NULL DEFAULT (datetime('now')),"
                "  updated_at TEXT NOT NULL DEFAULT (datetime('now'))"
                ")"
            )
            # ── Parte 3: Trazabilidad ──────────────────────────────────────
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_trazabilidad ("
                "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "  ticket_id TEXT NOT NULL REFERENCES rfp_tickets(ticket_id),"
                "  node_id TEXT NOT NULL,"
                "  agent TEXT NOT NULL,"
                "  input_summary TEXT,"
                "  output_summary TEXT,"
                "  timestamp TEXT NOT NULL"
                ")"
            )
            # ── Parte 3: Conflict Records ──────────────────────────────────
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_conflicts ("
                "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "  ticket_id TEXT NOT NULL REFERENCES rfp_tickets(ticket_id),"
                "  conflict_type TEXT NOT NULL,"
                "  departments TEXT NOT NULL,"
                "  description TEXT,"
                "  resolved_by TEXT NOT NULL,"
                "  resolution TEXT,"
                "  resolved_at TEXT"
                ")"
            )
            # ── Parte 3: Final Document ────────────────────────────────────
            c.execute(
                "CREATE TABLE IF NOT EXISTS rfp_final_documents ("
                "  ticket_id TEXT PRIMARY KEY REFERENCES rfp_tickets(ticket_id),"
                "  content TEXT NOT NULL,"
                "  approved_by TEXT NOT NULL DEFAULT '[]',"
                "  conflicts_resolved TEXT NOT NULL DEFAULT '[]',"
                "  generated_at TEXT NOT NULL DEFAULT (datetime('now'))"
                ")"
            )

            if "idx_rfp_approvals_ticket" not in indexes:
                c.execute("CREATE INDEX idx_rfp_approvals_ticket ON rfp_approval_requests (ticket_id, department_id)")
            if "idx_rfp_trazabilidad_ticket" not in indexes:
                c.execute("CREATE INDEX idx_rfp_trazabilidad_ticket ON rfp_trazabilidad (ticket_id)")
            c.commit()

    # ── Ticket CRUD ───────────────────────────────────────────────────────

    def create_ticket(self, ticket: Ticket) -> Ticket:
        with self._lock:
            self._connection.execute(
                """INSERT INTO rfp_tickets
                   (ticket_id, rfp_id, status, raw_pdf_path, error_message,
                    rejection_reason, classification_summary)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (ticket.ticket_id, ticket.rfp_id, ticket.status,
                 ticket.raw_pdf_path, ticket.error_message,
                 ticket.rejection_reason,
                 json.dumps(ticket.classification_summary) if ticket.classification_summary else None),
            )
            self._connection.commit()
        return ticket

    def get_ticket(self, ticket_id: str) -> Optional[Ticket]:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM rfp_tickets WHERE ticket_id = ?", (ticket_id,)
            ).fetchone()
        return _deserialize_ticket(dict(row)) if row else None

    def update_ticket_status(self, ticket_id: str, status: str,
                             error_message: Optional[str] = None,
                             rejection_reason: Optional[str] = None,
                             classification_summary: Optional[dict] = None) -> None:
        with self._lock:
            summary_json = json.dumps(classification_summary) if classification_summary else None
            self._connection.execute(
                """UPDATE rfp_tickets SET status=?, error_message=?,
                   rejection_reason=?, classification_summary=?,
                   updated_at=datetime('now')
                   WHERE ticket_id=?""",
                (status, error_message, rejection_reason, summary_json, ticket_id),
            )
            self._connection.commit()

    # ── Metadata ──────────────────────────────────────────────────────────

    def upsert_metadata(self, metadata: RFPMetadata) -> None:
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM rfp_metadata WHERE ticket_id = ?", (metadata.ticket_id,)
            ).fetchone()
            if row:
                self._connection.execute(
                    """UPDATE rfp_metadata SET client_name=?, client_country=?,
                       program_type=?, covered_population=?, deadline=?,
                       budget_range_low=?, budget_range_high=?, currency=?,
                       source_language=?, readability_flesch=?,
                       readability_dale_chall=?, word_count=?
                       WHERE ticket_id=?""",
                    (metadata.client_name, metadata.client_country,
                     metadata.program_type, metadata.covered_population,
                     _serialize(metadata.deadline),
                     metadata.budget_range_low, metadata.budget_range_high,
                     metadata.currency, metadata.source_language,
                     metadata.readability_flesch, metadata.readability_dale_chall,
                     metadata.word_count, metadata.ticket_id),
                )
            else:
                self._connection.execute(
                    """INSERT INTO rfp_metadata
                       (ticket_id, client_name, client_country, program_type,
                        covered_population, deadline, budget_range_low,
                        budget_range_high, currency, source_language,
                        readability_flesch, readability_dale_chall, word_count)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (metadata.ticket_id, metadata.client_name,
                     metadata.client_country, metadata.program_type,
                     metadata.covered_population, _serialize(metadata.deadline),
                     metadata.budget_range_low, metadata.budget_range_high,
                     metadata.currency, metadata.source_language,
                     metadata.readability_flesch, metadata.readability_dale_chall,
                     metadata.word_count),
                )
            self._connection.commit()

    # ── Sections ──────────────────────────────────────────────────────────

    def insert_section(self, ticket_id: str, section: DepartmentSection) -> None:
        with self._lock:
            self._connection.execute(
                """INSERT INTO rfp_department_sections
                   (ticket_id, department_id, key_aspects, contains_phi,
                    summary, confidence)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (ticket_id, section.department_id,
                 json.dumps(section.key_aspects),
                 int(section.contains_phi),
                 section.summary, section.confidence),
            )
            self._connection.commit()

    # ── Compliance Flags ──────────────────────────────────────────────────

    def insert_compliance_flag(self, ticket_id: str, flag: ComplianceFlag) -> None:
        with self._lock:
            self._connection.execute(
                """INSERT INTO rfp_compliance_flags
                   (ticket_id, flag_type, severity, description)
                   VALUES (?, ?, ?, ?)""",
                (ticket_id, flag.flag_type, flag.severity, flag.description),
            )
            self._connection.commit()

    # ── Query ─────────────────────────────────────────────────────────────

    def get_pipeline_result(self, ticket_id: str) -> Optional[PipelineResult]:
        ticket = self.get_ticket(ticket_id)
        if not ticket:
            return None
        result = PipelineResult(ticket=ticket)

        with self._lock:
            # Metadata
            row = self._connection.execute(
                "SELECT * FROM rfp_metadata WHERE ticket_id = ?", (ticket_id,)
            ).fetchone()
            if row:
                result.metadata = _deserialize_metadata(dict(row))

            # Sections
            rows = self._connection.execute(
                "SELECT * FROM rfp_department_sections WHERE ticket_id = ?",
                (ticket_id,)
            ).fetchall()
            for row in rows:
                result.department_sections.append(_deserialize_section(dict(row)))

            # Flags
            rows = self._connection.execute(
                "SELECT * FROM rfp_compliance_flags WHERE ticket_id = ?",
                (ticket_id,)
            ).fetchall()
            for row in rows:
                result.compliance_flags.append(_deserialize_flag(dict(row)))

        return result

    def list_tickets(self, limit: int = 50, offset: int = 0,
                     status: Optional[str] = None) -> List[Ticket]:
        with self._lock:
            if status:
                rows = self._connection.execute(
                    "SELECT * FROM rfp_tickets WHERE status = ? "
                    "ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (status, limit, offset),
                ).fetchall()
            else:
                rows = self._connection.execute(
                    "SELECT * FROM rfp_tickets ORDER BY created_at DESC "
                    "LIMIT ? OFFSET ?", (limit, offset),
                ).fetchall()
        return [_deserialize_ticket(dict(r)) for r in rows]

    # ── Parte 2: Drafts ─────────────────────────────────────────────────────

    def insert_draft(self, ticket_id: str, draft: "Draft") -> None:
        with self._lock:
            self._connection.execute(
                """INSERT INTO rfp_drafts
                   (ticket_id, department_id, content, iteration,
                    section_format, generator_feedback)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (ticket_id, draft.department_id, draft.content,
                 draft.iteration, draft.section_format,
                 draft.generator_feedback),
            )
            self._connection.commit()

    def get_drafts(self, ticket_id: str) -> List["Draft"]:
        from .models import Draft as _Draft
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM rfp_drafts WHERE ticket_id = ? "
                "ORDER BY department_id, iteration ASC",
                (ticket_id,),
            ).fetchall()
        drafts: List[_Draft] = []
        for row in rows:
            r = dict(row)
            drafts.append(_Draft(
                department_id=r["department_id"],
                content=r["content"],
                iteration=r["iteration"],
                section_format=r.get("section_format", "markdown"),
                generator_feedback=r.get("generator_feedback"),
                created_at=r.get("created_at"),
            ))
        return drafts

    # ── Parte 2: Evaluation Results ─────────────────────────────────────────

    def insert_evaluation(self, ticket_id: str, evaluation: "EvaluationResult") -> None:
        with self._lock:
            readability = evaluation.readability or {}
            relevance = evaluation.relevance or {}
            compliance = evaluation.compliance or {}
            self._connection.execute(
                """INSERT INTO rfp_evaluations
                   (ticket_id, section_id, overall_pass,
                    readability_pass, readability_score, readability_details,
                    relevance_pass, relevance_missing_aspects,
                    compliance_pass, compliance_rule_ids, compliance_violations,
                    feedback_for_generator)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (ticket_id, evaluation.section_id, int(evaluation.overall_pass),
                 int(readability.get("pass", False)), readability.get("score", 0.0),
                 readability.get("details", ""),
                 int(relevance.get("pass", False)),
                 json.dumps(relevance.get("missing_aspects", [])),
                 int(compliance.get("pass", False)),
                 json.dumps(compliance.get("rule_ids", [])),
                 json.dumps(compliance.get("violations", [])),
                 evaluation.feedback_for_generator),
            )
            self._connection.commit()

    def get_evaluations(self, ticket_id: str) -> List["EvaluationResult"]:
        from .models import EvaluationResult as _ER
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM rfp_evaluations WHERE ticket_id = ? "
                "ORDER BY evaluated_at ASC",
                (ticket_id,),
            ).fetchall()
        results: List[_ER] = []
        for row in rows:
            r = dict(row)
            missing_aspects = json.loads(r.get("relevance_missing_aspects") or "[]")
            rule_ids = json.loads(r.get("compliance_rule_ids") or "[]")
            violations = json.loads(r.get("compliance_violations") or "[]")
            results.append(_ER(
                section_id=r["section_id"],
                readability={
                    "pass": bool(r.get("readability_pass", 0)),
                    "score": r.get("readability_score", 0.0),
                    "details": r.get("readability_details", ""),
                },
                relevance={
                    "pass": bool(r.get("relevance_pass", 0)),
                    "missing_aspects": missing_aspects,
                },
                compliance={
                    "pass": bool(r.get("compliance_pass", 0)),
                    "rule_ids": rule_ids,
                    "violations": violations,
                },
                overall_pass=bool(r.get("overall_pass", 0)),
                feedback_for_generator=r.get("feedback_for_generator", ""),
                evaluated_at=r.get("evaluated_at"),
            ))
        return results

    # ═════════════════════════════════════════════════════════════════════
    # Parte 3 — Approval Requests
    # ═════════════════════════════════════════════════════════════════════

    def insert_approval_request(self, ticket_id: str, request: "ApprovalRequest") -> None:
        with self._lock:
            self._connection.execute(
                """INSERT INTO rfp_approval_requests
                   (ticket_id, department_id, draft_content, iteration,
                    approver_name, status, response_note)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (ticket_id, request.department_id, request.draft_content,
                 request.iteration, request.approver_name,
                 request.status, request.response_note),
            )
            self._connection.commit()

    def get_approval_requests(self, ticket_id: str) -> List["ApprovalRequest"]:
        from .models import ApprovalRequest as _AR
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM rfp_approval_requests WHERE ticket_id = ? "
                "ORDER BY department_id, created_at ASC",
                (ticket_id,),
            ).fetchall()
        results: List[_AR] = []
        for row in rows:
            r = dict(row)
            results.append(_AR(
                department_id=r["department_id"],
                draft_content=r["draft_content"],
                iteration=r.get("iteration", 0),
                approver_name=r.get("approver_name", ""),
                status=r.get("status", "pending"),
                response_note=r.get("response_note"),
                reviewed_at=r.get("reviewed_at"),
            ))
        return results

    def update_approval_status(self, ticket_id: str, department_id: str,
                                status: str, response_note: Optional[str] = None) -> None:
        with self._lock:
            self._connection.execute(
                """UPDATE rfp_approval_requests
                   SET status=?, response_note=?, reviewed_at=datetime('now')
                   WHERE ticket_id=? AND department_id=? AND status='pending'""",
                (status, response_note, ticket_id, department_id),
            )
            self._connection.commit()

    # ═════════════════════════════════════════════════════════════════════
    # Parte 3 — Part3 State (checkpointer)
    # ═════════════════════════════════════════════════════════════════════

    def save_part3_state(self, ticket_id: str, state: "Part3State") -> None:
        with self._lock:
            existing = self._connection.execute(
                "SELECT 1 FROM rfp_part3_state WHERE ticket_id = ?", (ticket_id,)
            ).fetchone()
            state_json = json.dumps({
                "ticket_id": state.ticket_id,
                "departments": state.departments,
                "department_status": state.department_status,
                "approval_requests": state.approval_requests,
                "conflicts": state.conflicts,
                "current_stage": state.current_stage,
                "iteration_count": state.iteration_count,
                "esperando_aprobacion_desde": state.esperando_aprobacion_desde,
            }, default=_serialize)
            if existing:
                self._connection.execute(
                    "UPDATE rfp_part3_state SET state_json=?, updated_at=datetime('now') "
                    "WHERE ticket_id=?",
                    (state_json, ticket_id),
                )
            else:
                self._connection.execute(
                    "INSERT INTO rfp_part3_state (ticket_id, state_json) VALUES (?, ?)",
                    (ticket_id, state_json),
                )
            self._connection.commit()

    def get_part3_state(self, ticket_id: str) -> Optional["Part3State"]:
        from .models import Part3State as _S
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM rfp_part3_state WHERE ticket_id = ?", (ticket_id,)
            ).fetchone()
        if not row:
            return None
        r = dict(row)
        state_data = json.loads(r["state_json"])
        return _S(
            ticket_id=state_data.get("ticket_id", ticket_id),
            departments=state_data.get("departments", []),
            department_status=state_data.get("department_status", {}),
            approval_requests=state_data.get("approval_requests", []),
            conflicts=state_data.get("conflicts", []),
            current_stage=state_data.get("current_stage", "pendiente"),
            iteration_count=state_data.get("iteration_count", 0),
            esperando_aprobacion_desde=state_data.get("esperando_aprobacion_desde"),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
        )

    # ═════════════════════════════════════════════════════════════════════
    # Parte 3 — Trazabilidad
    # ═════════════════════════════════════════════════════════════════════

    def insert_trazabilidad(self, ticket_id: str, entry: "TrazabilidadEntry") -> None:
        with self._lock:
            self._connection.execute(
                """INSERT INTO rfp_trazabilidad
                   (ticket_id, node_id, agent, input_summary, output_summary, timestamp)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (ticket_id, entry.node_id, entry.agent,
                 entry.input_summary, entry.output_summary,
                 entry.timestamp),
            )
            self._connection.commit()

    def get_trazabilidad(self, ticket_id: str) -> List["TrazabilidadEntry"]:
        from .models import TrazabilidadEntry as _TE
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM rfp_trazabilidad WHERE ticket_id = ? ORDER BY timestamp ASC",
                (ticket_id,),
            ).fetchall()
        results: List[_TE] = []
        for row in rows:
            r = dict(row)
            results.append(_TE(
                node_id=r["node_id"],
                agent=r["agent"],
                input_summary=r.get("input_summary", ""),
                output_summary=r.get("output_summary", ""),
                timestamp=r["timestamp"],
            ))
        return results

    # ═════════════════════════════════════════════════════════════════════
    # Parte 3 — Conflict Records
    # ═════════════════════════════════════════════════════════════════════

    def insert_conflict(self, ticket_id: str, conflict: "ConflictRecord") -> None:
        with self._lock:
            self._connection.execute(
                """INSERT INTO rfp_conflicts
                   (ticket_id, conflict_type, departments, description,
                    resolved_by, resolution, resolved_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (ticket_id, conflict.conflict_type,
                 json.dumps(conflict.departments),
                 conflict.description, conflict.resolved_by,
                 conflict.resolution, conflict.resolved_at),
            )
            self._connection.commit()

    def get_conflicts(self, ticket_id: str) -> List["ConflictRecord"]:
        from .models import ConflictRecord as _CR
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM rfp_conflicts WHERE ticket_id = ? ORDER BY resolved_at ASC",
                (ticket_id,),
            ).fetchall()
        results: List[_CR] = []
        for row in rows:
            r = dict(row)
            results.append(_CR(
                conflict_type=r["conflict_type"],
                departments=json.loads(r.get("departments", "[]")),
                description=r.get("description", ""),
                resolved_by=r.get("resolved_by", ""),
                resolution=r.get("resolution", ""),
                resolved_at=r.get("resolved_at"),
            ))
        return results

    # ═════════════════════════════════════════════════════════════════════
    # Parte 3 — Final Document
    # ═════════════════════════════════════════════════════════════════════

    def save_final_document(self, ticket_id: str, document: "FinalDocument") -> None:
        with self._lock:
            existing = self._connection.execute(
                "SELECT 1 FROM rfp_final_documents WHERE ticket_id = ?", (ticket_id,)
            ).fetchone()
            if existing:
                self._connection.execute(
                    """UPDATE rfp_final_documents
                       SET content=?, approved_by=?, conflicts_resolved=?, generated_at=datetime('now')
                       WHERE ticket_id=?""",
                    (document.content,
                     json.dumps(document.approved_by),
                     json.dumps(document.conflicts_resolved),
                     ticket_id),
                )
            else:
                self._connection.execute(
                    """INSERT INTO rfp_final_documents
                       (ticket_id, content, approved_by, conflicts_resolved)
                       VALUES (?, ?, ?, ?)""",
                    (ticket_id, document.content,
                     json.dumps(document.approved_by),
                     json.dumps(document.conflicts_resolved)),
                )
            self._connection.commit()

    def get_final_document(self, ticket_id: str) -> Optional["FinalDocument"]:
        from .models import FinalDocument as _FD
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM rfp_final_documents WHERE ticket_id = ?", (ticket_id,)
            ).fetchone()
        if not row:
            return None
        r = dict(row)
        return _FD(
            ticket_id=r["ticket_id"],
            content=r["content"],
            approved_by=json.loads(r.get("approved_by", "[]")),
            conflicts_resolved=json.loads(r.get("conflicts_resolved", "[]")),
            generated_at=r.get("generated_at"),
        )

    def close(self) -> None:
        self._connection.close()


# ─── Supabase (producción) ────────────────────────────────────────────────────

class SupabaseRFPStore(RFPStore):
    """Store via PostgREST (Supabase). Requiere env vars SUPABASE_URL y SUPABASE_SERVICE_ROLE_KEY."""

    def __init__(self) -> None:
        self.url = os.environ.get("SUPABASE_URL", "").rstrip("/")
        self.key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
        if not self.url or not self.key:
            raise RuntimeError("SupabaseRFPStore requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY")

    def _request(self, method: str, table: str, data: Any = None,
                 params: Optional[Dict[str, str]] = None) -> Any:
        import json as _json
        uri = f"{self.url}/rest/v1/{table}"
        if params:
            qs = "&".join(f"{k}={v}" for k, v in params.items())
            uri += f"?{qs}"
        headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        }
        body = _json.dumps(data).encode() if data else None
        req = URLRequest(uri, data=body, headers=headers, method=method)
        try:
            resp = urlopen(req)
            raw = resp.read().decode()
            return _json.loads(raw) if raw.strip() else None
        except HTTPError as e:
            body = e.read().decode()
            LOGGER.error("SupabaseRFPStore HTTP %s: %s", e.code, body)
            raise RuntimeError(f"Supabase error ({e.code}): {body}") from e
        except URLError as e:
            LOGGER.error("SupabaseRFPStore connection error: %s", e)
            raise RuntimeError(f"Supabase connection error: {e}") from e

    def create_ticket(self, ticket: Ticket) -> Ticket:
        data = {
            "ticket_id": ticket.ticket_id,
            "rfp_id": ticket.rfp_id,
            "status": ticket.status,
            "raw_pdf_path": ticket.raw_pdf_path,
            "error_message": ticket.error_message,
            "rejection_reason": ticket.rejection_reason,
            "classification_summary": ticket.classification_summary,
        }
        self._request("POST", "rfp_tickets", data)
        return ticket

    def get_ticket(self, ticket_id: str) -> Optional[Ticket]:
        result = self._request("GET", "rfp_tickets",
                               params={"ticket_id": f"eq.{ticket_id}", "limit": "1"})
        if not result:
            return None
        return _deserialize_ticket(result[0])

    def update_ticket_status(self, ticket_id: str, status: str,
                             error_message: Optional[str] = None,
                             rejection_reason: Optional[str] = None,
                             classification_summary: Optional[dict] = None) -> None:
        data = {
            "status": status,
            "error_message": error_message,
            "rejection_reason": rejection_reason,
            "classification_summary": classification_summary,
        }
        data = {k: v for k, v in data.items() if v is not None}
        self._request("PATCH", "rfp_tickets", data,
                      params={"ticket_id": f"eq.{ticket_id}"})

    def upsert_metadata(self, metadata: RFPMetadata) -> None:
        data = {
            "ticket_id": metadata.ticket_id,
            "client_name": metadata.client_name,
            "client_country": metadata.client_country,
            "program_type": metadata.program_type,
            "covered_population": metadata.covered_population,
            "deadline": _serialize(metadata.deadline),
            "budget_range_low": metadata.budget_range_low,
            "budget_range_high": metadata.budget_range_high,
            "currency": metadata.currency,
            "source_language": metadata.source_language,
            "readability_flesch": metadata.readability_flesch,
            "readability_dale_chall": metadata.readability_dale_chall,
            "word_count": metadata.word_count,
        }
        self._request("POST", "rfp_metadata", data,
                      params={"on_conflict": "ticket_id"})

    def insert_section(self, ticket_id: str, section: DepartmentSection) -> None:
        data = {
            "ticket_id": ticket_id,
            "department_id": section.department_id,
            "key_aspects": section.key_aspects,
            "contains_phi": section.contains_phi,
            "summary": section.summary,
            "confidence": section.confidence,
        }
        self._request("POST", "rfp_department_sections", data)

    def insert_compliance_flag(self, ticket_id: str, flag: ComplianceFlag) -> None:
        data = {
            "ticket_id": ticket_id,
            "flag_type": flag.flag_type,
            "severity": flag.severity,
            "description": flag.description,
        }
        self._request("POST", "rfp_compliance_flags", data)

    def get_pipeline_result(self, ticket_id: str) -> Optional[PipelineResult]:
        ticket = self.get_ticket(ticket_id)
        if not ticket:
            return None
        result = PipelineResult(ticket=ticket)

        meta_result = self._request(
            "GET", "rfp_metadata",
            params={"ticket_id": f"eq.{ticket_id}", "limit": "1"}
        )
        if meta_result:
            result.metadata = _deserialize_metadata(meta_result[0])

        sections = self._request(
            "GET", "rfp_department_sections",
            params={"ticket_id": f"eq.{ticket_id}"}
        )
        if sections:
            for s in sections:
                result.department_sections.append(_deserialize_section(s))

        flags = self._request(
            "GET", "rfp_compliance_flags",
            params={"ticket_id": f"eq.{ticket_id}"}
        )
        if flags:
            for f in flags:
                result.compliance_flags.append(_deserialize_flag(f))

        return result

    def list_tickets(self, limit: int = 50, offset: int = 0,
                     status: Optional[str] = None) -> List[Ticket]:
        params: Dict[str, str] = {
            "limit": str(limit),
            "offset": str(offset),
            "order": "created_at.desc",
        }
        if status:
            params["status"] = f"eq.{status}"
        result = self._request("GET", "rfp_tickets", params=params)
        return [_deserialize_ticket(r) for r in (result or [])]

    # ── Parte 2: Drafts ─────────────────────────────────────────────────────

    def insert_draft(self, ticket_id: str, draft: "Draft") -> None:
        data = {
            "ticket_id": ticket_id,
            "department_id": draft.department_id,
            "content": draft.content,
            "iteration": draft.iteration,
            "section_format": draft.section_format,
            "generator_feedback": draft.generator_feedback,
        }
        self._request("POST", "rfp_drafts", data)

    def get_drafts(self, ticket_id: str) -> List["Draft"]:
        from .models import Draft as _Draft
        result = self._request(
            "GET", "rfp_drafts",
            params={"ticket_id": f"eq.{ticket_id}", "order": "department_id,iteration.asc"},
        )
        drafts: List[_Draft] = []
        for r in result or []:
            drafts.append(_Draft(
                department_id=r["department_id"],
                content=r["content"],
                iteration=r.get("iteration", 0),
                section_format=r.get("section_format", "markdown"),
                generator_feedback=r.get("generator_feedback"),
                created_at=r.get("created_at"),
            ))
        return drafts

    # ── Parte 2: Evaluation Results ─────────────────────────────────────────

    def insert_evaluation(self, ticket_id: str, evaluation: "EvaluationResult") -> None:
        readability = evaluation.readability or {}
        relevance = evaluation.relevance or {}
        compliance = evaluation.compliance or {}
        data = {
            "ticket_id": ticket_id,
            "section_id": evaluation.section_id,
            "overall_pass": evaluation.overall_pass,
            "readability_pass": readability.get("pass", False),
            "readability_score": readability.get("score", 0.0),
            "readability_details": readability.get("details", ""),
            "relevance_pass": relevance.get("pass", False),
            "relevance_missing_aspects": relevance.get("missing_aspects", []),
            "compliance_pass": compliance.get("pass", False),
            "compliance_rule_ids": compliance.get("rule_ids", []),
            "compliance_violations": compliance.get("violations", []),
            "feedback_for_generator": evaluation.feedback_for_generator,
        }
        self._request("POST", "rfp_evaluations", data)

    def get_evaluations(self, ticket_id: str) -> List["EvaluationResult"]:
        from .models import EvaluationResult as _ER
        result = self._request(
            "GET", "rfp_evaluations",
            params={"ticket_id": f"eq.{ticket_id}", "order": "evaluated_at.asc"},
        )
        evals: List[_ER] = []
        for r in result or []:
            evals.append(_ER(
                section_id=r["section_id"],
                readability={
                    "pass": r.get("readability_pass", False),
                    "score": r.get("readability_score", 0.0),
                    "details": r.get("readability_details", ""),
                },
                relevance={
                    "pass": r.get("relevance_pass", False),
                    "missing_aspects": r.get("relevance_missing_aspects", []),
                },
                compliance={
                    "pass": r.get("compliance_pass", False),
                    "rule_ids": r.get("compliance_rule_ids", []),
                    "violations": r.get("compliance_violations", []),
                },
                overall_pass=r.get("overall_pass", False),
                feedback_for_generator=r.get("feedback_for_generator", ""),
                evaluated_at=r.get("evaluated_at"),
            ))
        return evals

    # ═════════════════════════════════════════════════════════════════════
    # Parte 3 — Approval Requests (Supabase)
    # ═════════════════════════════════════════════════════════════════════

    def insert_approval_request(self, ticket_id: str, request: "ApprovalRequest") -> None:
        data = {
            "ticket_id": ticket_id,
            "department_id": request.department_id,
            "draft_content": request.draft_content,
            "iteration": request.iteration,
            "approver_name": request.approver_name,
            "status": request.status,
            "response_note": request.response_note,
        }
        self._request("POST", "rfp_approval_requests", data)

    def get_approval_requests(self, ticket_id: str) -> List["ApprovalRequest"]:
        from .models import ApprovalRequest as _AR
        result = self._request(
            "GET", "rfp_approval_requests",
            params={"ticket_id": f"eq.{ticket_id}", "order": "department_id.asc"},
        )
        results: List[_AR] = []
        for r in result or []:
            results.append(_AR(
                department_id=r["department_id"],
                draft_content=r["draft_content"],
                iteration=r.get("iteration", 0),
                approver_name=r.get("approver_name", ""),
                status=r.get("status", "pending"),
                response_note=r.get("response_note"),
                reviewed_at=r.get("reviewed_at"),
            ))
        return results

    def update_approval_status(self, ticket_id: str, department_id: str,
                                status: str, response_note: Optional[str] = None) -> None:
        data = {"status": status, "response_note": response_note, "reviewed_at": datetime.now(timezone.utc).isoformat()}
        data = {k: v for k, v in data.items() if v is not None}
        self._request("PATCH", "rfp_approval_requests", data,
                      params={"ticket_id": f"eq.{ticket_id}", "department_id": f"eq.{department_id}", "status": "eq.pending"})

    # ═════════════════════════════════════════════════════════════════════
    # Parte 3 — Part3 State (Supabase)
    # ═════════════════════════════════════════════════════════════════════

    def save_part3_state(self, ticket_id: str, state: "Part3State") -> None:
        state_json = json.dumps({
            "ticket_id": state.ticket_id,
            "departments": state.departments,
            "department_status": state.department_status,
            "approval_requests": state.approval_requests,
            "conflicts": state.conflicts,
            "current_stage": state.current_stage,
            "iteration_count": state.iteration_count,
            "esperando_aprobacion_desde": state.esperando_aprobacion_desde,
        }, default=_serialize)
        data = {"ticket_id": ticket_id, "state_json": state_json}
        self._request("POST", "rfp_part3_state", data,
                      params={"on_conflict": "ticket_id"})

    def get_part3_state(self, ticket_id: str) -> Optional["Part3State"]:
        from .models import Part3State as _S
        result = self._request(
            "GET", "rfp_part3_state",
            params={"ticket_id": f"eq.{ticket_id}", "limit": "1"},
        )
        if not result:
            return None
        r = result[0]
        state_data = json.loads(r["state_json"])
        return _S(
            ticket_id=state_data.get("ticket_id", ticket_id),
            departments=state_data.get("departments", []),
            department_status=state_data.get("department_status", {}),
            approval_requests=state_data.get("approval_requests", []),
            conflicts=state_data.get("conflicts", []),
            current_stage=state_data.get("current_stage", "pendiente"),
            iteration_count=state_data.get("iteration_count", 0),
            esperando_aprobacion_desde=state_data.get("esperando_aprobacion_desde"),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
        )

    # ═════════════════════════════════════════════════════════════════════
    # Parte 3 — Trazabilidad (Supabase)
    # ═════════════════════════════════════════════════════════════════════

    def insert_trazabilidad(self, ticket_id: str, entry: "TrazabilidadEntry") -> None:
        data = {
            "ticket_id": ticket_id,
            "node_id": entry.node_id,
            "agent": entry.agent,
            "input_summary": entry.input_summary,
            "output_summary": entry.output_summary,
            "timestamp": entry.timestamp,
        }
        self._request("POST", "rfp_trazabilidad", data)

    def get_trazabilidad(self, ticket_id: str) -> List["TrazabilidadEntry"]:
        from .models import TrazabilidadEntry as _TE
        result = self._request(
            "GET", "rfp_trazabilidad",
            params={"ticket_id": f"eq.{ticket_id}", "order": "timestamp.asc"},
        )
        results: List[_TE] = []
        for r in result or []:
            results.append(_TE(
                node_id=r["node_id"],
                agent=r["agent"],
                input_summary=r.get("input_summary", ""),
                output_summary=r.get("output_summary", ""),
                timestamp=r["timestamp"],
            ))
        return results

    # ═════════════════════════════════════════════════════════════════════
    # Parte 3 — Conflict Records (Supabase)
    # ═════════════════════════════════════════════════════════════════════

    def insert_conflict(self, ticket_id: str, conflict: "ConflictRecord") -> None:
        data = {
            "ticket_id": ticket_id,
            "conflict_type": conflict.conflict_type,
            "departments": json.dumps(conflict.departments),
            "description": conflict.description,
            "resolved_by": conflict.resolved_by,
            "resolution": conflict.resolution,
            "resolved_at": conflict.resolved_at,
        }
        self._request("POST", "rfp_conflicts", data)

    def get_conflicts(self, ticket_id: str) -> List["ConflictRecord"]:
        from .models import ConflictRecord as _CR
        result = self._request(
            "GET", "rfp_conflicts",
            params={"ticket_id": f"eq.{ticket_id}", "order": "resolved_at.asc"},
        )
        results: List[_CR] = []
        for r in result or []:
            results.append(_CR(
                conflict_type=r["conflict_type"],
                departments=json.loads(r.get("departments", "[]")),
                description=r.get("description", ""),
                resolved_by=r.get("resolved_by", ""),
                resolution=r.get("resolution", ""),
                resolved_at=r.get("resolved_at"),
            ))
        return results

    # ═════════════════════════════════════════════════════════════════════
    # Parte 3 — Final Document (Supabase)
    # ═════════════════════════════════════════════════════════════════════

    def save_final_document(self, ticket_id: str, document: "FinalDocument") -> None:
        data = {
            "ticket_id": ticket_id,
            "content": document.content,
            "approved_by": json.dumps(document.approved_by),
            "conflicts_resolved": json.dumps(document.conflicts_resolved),
        }
        self._request("POST", "rfp_final_documents", data,
                      params={"on_conflict": "ticket_id"})

    def get_final_document(self, ticket_id: str) -> Optional["FinalDocument"]:
        from .models import FinalDocument as _FD
        result = self._request(
            "GET", "rfp_final_documents",
            params={"ticket_id": f"eq.{ticket_id}", "limit": "1"},
        )
        if not result:
            return None
        r = result[0]
        return _FD(
            ticket_id=r["ticket_id"],
            content=r["content"],
            approved_by=json.loads(r.get("approved_by", "[]")),
            conflicts_resolved=json.loads(r.get("conflicts_resolved", "[]")),
            generated_at=r.get("generated_at"),
        )

    def close(self) -> None:
        pass


# ─── Factory ──────────────────────────────────────────────────────────────────

def create_rfp_store() -> RFPStore:
    """Crea el store apropiado según la configuración del entorno.

    Usa Supabase si SUPABASE_URL y SUPABASE_SERVICE_ROLE_KEY están configuradas,
    de lo contrario usa SQLite.
    """
    url = os.environ.get("SUPABASE_URL", "")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if url and key:
        LOGGER.info("Using SupabaseRFPStore")
        return SupabaseRFPStore()
    LOGGER.info("Using SQLiteRFPStore (local dev)")
    return SQLiteRFPStore()