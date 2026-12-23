"""
Modelos para rfp_intake pipeline (Partes 1 y 2).

Estos modelos representan las entidades del pipeline, sin dependencia
directa de SQLModel/ORM. El DB layer se encarga de la persistencia.

Parte 1: Ticket, RFPMetadata, DepartmentSection, ComplianceFlag, PipelineResult
Parte 2: Draft, EvaluationResult, EvaluationCriteria, Part2Handoff
"""

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import List, Optional


# ═══════════════════════════════════════════════════════════════════════════════
# Parte 1 — Modelos existentes
# ═══════════════════════════════════════════════════════════════════════════════


# ─── Ticket ───────────────────────────────────────────────────────────────────

@dataclass
class Ticket:
    """Máquina de estados del pipeline de admisión de RFP.

    Estados Parte 1:
      analizando            → el pipeline está procesando el documento
      descartado            → el clasificador determinó que no es una RFP válida
      analisis_completo     → análisis terminado, listo para handoff (Parte 2)

    Estados Parte 2:
      generando_borrador    → generando borradores por departamento
      en_evaluacion         → ciclo generador-evaluador en curso
      needs_human_review    → agotó iteraciones, requiere revisión manual
      borrador_completo     → todas las secciones aprobaron evaluación

    Estados Parte 3:
      esperando_aprobacion  → esperando respuesta humana (HITL)
      terminado             → documento final generado y aprobado
    """
    ticket_id: str = ""
    rfp_id: str = ""
    status: str = "analizando"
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


# ═══════════════════════════════════════════════════════════════════════════════
# Parte 2 — Modelos de generación y evaluación
# ═══════════════════════════════════════════════════════════════════════════════

DEPARTMENTS_PART2 = [
    "revenue",       # Revenue Cycle — propuesta económica del programa
    "clinical",      # Clinical Operations — propuesta clínica y staffing
    "compliance",    # Compliance & Regulatory — cumplimiento normativo
]


@dataclass
class Draft:
    """Borrador de propuesta económica generado para un departamento.

    Cada departamento produce su propio borrador basado en el resumen
    (key_aspects) que la Parte 1 extrajo del PDF original. El generador
    NO debe re-ingestar el PDF crudo.

    Attributes:
        department_id:  Identificador del departamento (revenue|clinical|compliance)
        content:        Texto del borrador generado
        iteration:      Número de iteración (0-based)
        section_format: Formato esperado según company-BRIEFING.md
        generator_feedback: Último feedback recibido del evaluador (si aplica)
    """
    department_id: str
    content: str
    iteration: int = 0
    section_format: str = "markdown"
    generator_feedback: Optional[str] = None
    created_at: Optional[datetime] = None


@dataclass
class EvaluationCriteria:
    """Resultados individuales de cada criterio de evaluación."""

    readability: dict = field(default_factory=lambda: {
        "pass": False,
        "score": 0.0,
        "details": "",
    })
    relevance: dict = field(default_factory=lambda: {
        "pass": False,
        "missing_aspects": [],
    })
    compliance: dict = field(default_factory=lambda: {
        "pass": False,
        "rule_ids": [],
        "violations": [],
    })


@dataclass
class EvaluationResult:
    """Resultado estructurado de la evaluación de una sección.

    Esta estructura sigue el contrato definido en las especificaciones
    de la Parte 2 del Hito 9.

    Attributes:
        section_id:        ID del departamento evaluado
        readability:       { pass, score, details }
        relevance:         { pass, missing_aspects[] }
        compliance:        { pass, rule_ids[], violations[] }
        overall_pass:      True si todos los criterios pasan
        feedback_for_generator: Texto concreto y accionable para el generador
        evaluated_at:      Timestamp de la evaluación
    """
    section_id: str
    readability: dict = field(default_factory=lambda: {
        "pass": False,
        "score": 0.0,
        "details": "",
    })
    relevance: dict = field(default_factory=lambda: {
        "pass": False,
        "missing_aspects": [],
    })
    compliance: dict = field(default_factory=lambda: {
        "pass": False,
        "rule_ids": [],
        "violations": [],
    })
    overall_pass: bool = False
    feedback_for_generator: str = ""
    evaluated_at: Optional[datetime] = None


@dataclass
class Part2Handoff:
    """Handoff estructurado de la Parte 2 hacia la Parte 3.

    Contiene el estado final de cada departamento: borrador + evaluación.
    Si una sección agotó iteraciones, incluye el último borrador y su
    EvaluationResult, con needs_human_review=True.
    """
    ticket_id: str
    departments: List[dict] = field(default_factory=list)
    needs_human_review: bool = False
    completed_at: Optional[datetime] = None


# ═══════════════════════════════════════════════════════════════════════════════
# Parte 3 — Aprobación humana, árbitro y documento final
# ═══════════════════════════════════════════════════════════════════════════════

# Aprobadores por departamento (desde CONTEXT.es.md)
APPROVERS = {
    "revenue": "Tom Callahan",       # Revenue Cycle & Billing
    "clinical": "Dr. Marcus Reid",   # Clinical Operations
    "compliance": "Claire Whitfield", # Compliance & Data Governance
}

# Árbitro fijo — CEO / Directora Ejecutiva
ARBITER_NAME = "Dra. Sandra Okonkwo"

# Triggers de conflicto — cuando dos departamentos tienen posiciones encontradas
CONFLICT_TRIGGERS = [
    "budget_vs_staffing",       # Revenue (budget) vs Clinical (staff needs)
    "compliance_vs_operations", # Compliance (restrictions) vs Clinical (operational needs)
    "budget_vs_compliance",     # Revenue (cost) vs Compliance (required investments)
]


@dataclass
class ApprovalRequest:
    """Solicitud de aprobación de un borrador departamental.

    Attributes:
        department_id:     Departamento a aprobar (revenue|clinical|compliance)
        draft_content:     Contenido del borrador a aprobar
        iteration:         Iteración del borrador
        approver_name:     Nombre del aprobador designado
        status:            pending | approved | rejected | changes_requested
        response_note:     Nota del aprobador (razón de rechazo o solicitud de cambios)
        reviewed_at:       Cuándo se revisó
    """
    department_id: str
    draft_content: str
    iteration: int = 0
    approver_name: str = ""
    status: str = "pending"  # pending | approved | rejected | changes_requested
    response_note: Optional[str] = None
    reviewed_at: Optional[datetime] = None


@dataclass
class Part3State:
    """Estado del pipeline de Parte 3, persistido vía checkpointer.

    Se almacena como JSON en la tabla rfp_part3_state.

    Attributes:
        ticket_id:            ID del ticket
        departments:          Lista de departamentos involucrados
        department_status:    Estado por departamento (pending|awaiting_approval|approved|conflict|finalized)
        approval_requests:    Solicitudes de aprobación generadas
        conflicts:            Conflictos detectados entre departamentos
        current_stage:        En qué etapa está el pipeline
        iteration_count:      Contador de iteraciones totales
        esperando_aprobacion_desde: Timestamp desde que entró en espera
    """
    ticket_id: str
    departments: List[str] = field(default_factory=lambda: list(DEPARTMENTS_PART2))
    department_status: dict = field(default_factory=dict)
    approval_requests: List[dict] = field(default_factory=list)
    conflicts: List[dict] = field(default_factory=list)
    current_stage: str = "pendiente"  # pendiente | esperando_aprobacion | arbitraje | finalizando | terminado
    iteration_count: int = 0
    esperando_aprobacion_desde: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@dataclass
class TrazabilidadEntry:
    """Registro de trazabilidad de una ejecución de nodo.

    Cada nodo del pipeline (generar, evaluar, aprobar, arbitrar, finalizar)
    registra un entry con esta estructura.
    """
    node_id: str
    agent: str  # Qué agente/nodo ejecutó
    input_summary: str  # Resumen del input
    output_summary: str  # Resumen del output
    timestamp: str  # ISO timestamp


@dataclass
class ConflictRecord:
    """Registro de un conflicto entre departamentos.

    Attributes:
        conflict_type:  Tipo de conflicto (budget_vs_staffing, compliance_vs_operations, etc.)
        departments:    Departamentos involucrados
        description:    Descripción del conflicto
        resolved_by:    Árbitro que resolvió (ARBITER_NAME)
        resolution:     Decisión del árbitro
        resolved_at:    Timestamp de resolución
    """
    conflict_type: str
    departments: List[str]
    description: str
    resolved_by: str = ARBITER_NAME
    resolution: str = ""
    resolved_at: Optional[str] = None


@dataclass
class FinalDocument:
    """Documento final consolidado de la propuesta.

    Se genera cuando todos los departamentos han aprobado.
    """
    ticket_id: str
    content: str  # Documento completo en markdown
    approved_by: List[dict] = field(default_factory=list)  # [{department, approver, approved_at}]
    conflicts_resolved: List[dict] = field(default_factory=list)
    generated_at: Optional[str] = None