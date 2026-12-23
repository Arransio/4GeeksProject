"""
Modelos para rfp_intake pipeline.

Estos modelos representan las entidades del pipeline, sin dependencia
directa de SQLModel/ORM. El DB layer se encarga de la persistencia.
"""

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import List, Optional


# ─── Ticket ───────────────────────────────────────────────────────────────────

@dataclass
class Ticket:
    """Máquina de estados del pipeline de admisión de RFP."""

    ticket_id: str
    rfp_id: str
    status: str = "analizando"  # analizando | descartado | analisis_completo
    raw_pdf_path: str = ""
    error_message: Optional[str] = None
    rejection_reason: Optional[str] = None
    classification_summary: Optional[dict] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex[:12]

    @staticmethod
    def new(ticket_id: str = None, rfp_id: str = None, raw_pdf_path: str = "",
            **kwargs) -> "Ticket":
        return Ticket(
            ticket_id=ticket_id or Ticket.new_id(),
            rfp_id=rfp_id or Ticket.new_id(),
            raw_pdf_path=raw_pdf_path,
            **kwargs
        )


# ─── RFPMetadata ──────────────────────────────────────────────────────────────

@dataclass
class RFPMetadata:
    """Datos estructurados extraídos de la RFP."""

    ticket_id: str
    client_name: Optional[str] = None
    client_country: Optional[str] = None
    program_type: Optional[str] = None
    covered_population: Optional[str] = None
    deadline: Optional[date] = None
    budget_range_low: Optional[float] = None
    budget_range_high: Optional[float] = None
    currency: str = "USD"
    source_language: str = "en"
    readability_flesch: Optional[float] = None
    readability_dale_chall: Optional[float] = None
    word_count: Optional[int] = None
    extracted_at: Optional[datetime] = None


# ─── DepartmentSection ────────────────────────────────────────────────────────

@dataclass
class DepartmentSection:
    """Análisis de un departamento específico sobre la RFP."""

    department_id: str
    key_aspects: List[dict] = field(default_factory=list)
    contains_phi: bool = False
    summary: Optional[str] = None
    confidence: float = 0.0
    created_at: Optional[datetime] = None


# ─── ComplianceFlag ───────────────────────────────────────────────────────────

@dataclass
class ComplianceFlag:
    """Alerta de compliance detectada durante el análisis."""

    flag_type: str
    severity: str = "warning"  # info | warning | critical
    description: str = ""


# ─── PipelineResult ───────────────────────────────────────────────────────────

@dataclass
class PipelineResult:
    """Resultado completo del pipeline de RFP."""

    ticket: Ticket
    metadata: Optional[RFPMetadata] = None
    department_sections: List[DepartmentSection] = field(default_factory=list)
    compliance_flags: List[ComplianceFlag] = field(default_factory=list)
    markdown_text: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "ticket": {
                "ticket_id": self.ticket.ticket_id,
                "rfp_id": self.ticket.rfp_id,
                "status": self.ticket.status,
                "rejection_reason": self.ticket.rejection_reason,
                "classification_summary": self.ticket.classification_summary,
            },
            "metadata": {
                "client_name": self.metadata.client_name if self.metadata else None,
                "client_country": self.metadata.client_country if self.metadata else None,
                "program_type": self.metadata.program_type if self.metadata else None,
                "covered_population": self.metadata.covered_population if self.metadata else None,
                "deadline": str(self.metadata.deadline) if self.metadata and self.metadata.deadline else None,
                "budget_range_low": self.metadata.budget_range_low if self.metadata else None,
                "budget_range_high": self.metadata.budget_range_high if self.metadata else None,
                "readability_flesch": self.metadata.readability_flesch if self.metadata else None,
            } if self.metadata else None,
            "department_sections": [
                {
                    "department_id": ds.department_id,
                    "key_aspects": ds.key_aspects,
                    "contains_phi": ds.contains_phi,
                    "summary": ds.summary,
                    "confidence": ds.confidence,
                }
                for ds in self.department_sections
            ],
            "compliance_flags": [
                {
                    "flag_type": cf.flag_type,
                    "severity": cf.severity,
                    "description": cf.description,
                }
                for cf in self.compliance_flags
            ],
        }