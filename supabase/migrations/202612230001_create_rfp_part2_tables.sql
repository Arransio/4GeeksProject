-- =============================================================================
-- Migration: 202612230001 — RFP Intake Parte 2: Generación y Evaluación
-- =============================================================================
--
-- Extiende el esquema de rfp_intake (Parte 1) con tablas para:
--   - rfp_drafts: borradores generados por departamento
--   - rfp_evaluations: resultados de evaluación (readability, relevance, compliance)
--   - Nueva CHECK en rfp_tickets.status para estados de Parte 2
--
-- Dependencia: migración 202612220001 (create_rfp_tables.sql)
--
-- Estados de ticket (completos):
--   analizando            → Parte 1: procesando el documento
--   descartado            → Parte 1: no es una RFP válida
--   analisis_completo     → Parte 1: análisis terminado, listo para Parte 2
--   generando_borrador    → Parte 2: generando borradores departamentales
--   en_evaluacion         → Parte 2: ciclo generador-evaluador en curso
--   needs_human_review    → Parte 2: agotó iteraciones, requiere revisión manual
--   borrador_completo     → Parte 2: todas las secciones aprobaron evaluación
-- =============================================================================

-- ── 1. Actualizar CHECK constraint de rfp_tickets ──────────────────────────

ALTER TABLE public.rfp_tickets
    DROP CONSTRAINT IF EXISTS rfp_tickets_status_check;

ALTER TABLE public.rfp_tickets
    ADD CONSTRAINT rfp_tickets_status_check
    CHECK (status IN (
        'analizando',
        'descartado',
        'analisis_completo',
        'generando_borrador',
        'en_evaluacion',
        'needs_human_review',
        'borrador_completo'
    ));


-- ── 2. rfp_drafts: borradores generados por departamento ───────────────────

CREATE TABLE IF NOT EXISTS public.rfp_drafts (
    id BIGSERIAL PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES public.rfp_tickets(ticket_id) ON DELETE CASCADE,
    department_id TEXT NOT NULL,
    content TEXT NOT NULL,
    iteration INTEGER NOT NULL DEFAULT 0,
    section_format TEXT NOT NULL DEFAULT 'markdown',
    generator_feedback TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rfp_drafts_ticket_dept_idx
    ON public.rfp_drafts (ticket_id, department_id);

CREATE INDEX IF NOT EXISTS rfp_drafts_ticket_iter_idx
    ON public.rfp_drafts (ticket_id, iteration DESC);


-- ── 3. rfp_evaluations: resultados de evaluación estructurados ─────────────

CREATE TABLE IF NOT EXISTS public.rfp_evaluations (
    id BIGSERIAL PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES public.rfp_tickets(ticket_id) ON DELETE CASCADE,
    section_id TEXT NOT NULL,
    overall_pass BOOLEAN NOT NULL DEFAULT FALSE,

    -- Readability
    readability_pass BOOLEAN NOT NULL DEFAULT FALSE,
    readability_score REAL DEFAULT 0.0,
    readability_details TEXT,

    -- Relevance
    relevance_pass BOOLEAN NOT NULL DEFAULT FALSE,
    relevance_missing_aspects JSONB DEFAULT '[]'::jsonb,

    -- Compliance
    compliance_pass BOOLEAN NOT NULL DEFAULT FALSE,
    compliance_rule_ids JSONB DEFAULT '[]'::jsonb,
    compliance_violations JSONB DEFAULT '[]'::jsonb,

    feedback_for_generator TEXT,
    evaluated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rfp_evaluations_ticket_sec_idx
    ON public.rfp_evaluations (ticket_id, section_id);

CREATE INDEX IF NOT EXISTS rfp_evaluations_ticket_eval_idx
    ON public.rfp_evaluations (ticket_id, evaluated_at DESC);


-- ── 4. RLS ─────────────────────────────────────────────────────────────────

ALTER TABLE public.rfp_drafts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.rfp_evaluations ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO service_role;