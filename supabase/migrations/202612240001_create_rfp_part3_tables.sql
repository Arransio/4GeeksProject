-- =============================================================================
-- Migration: 202612240001 — RFP Intake Parte 3: Aprobación Humana y Finalización
-- =============================================================================
--
-- Extiende el esquema de rfp_intake con tablas para:
--   - rfp_approval_requests: solicitudes de aprobación por departamento
--   - rfp_part3_state: checkpointer persistente del estado de Parte 3
--   - rfp_trazabilidad: registro de ejecución de cada nodo
--   - rfp_conflicts: conflictos detectados y resueltos por el árbitro
--   - rfp_final_documents: documento final consolidado de la propuesta
--
-- Dependencia: migración 202612230001 (create_rfp_part2_tables.sql)
--
-- Nuevos estados de ticket (Parte 3):
--   esperando_aprobacion  → Parte 3: esperando respuesta humana (HITL)
--   terminado             → Parte 3: documento final generado y aprobado
--
-- Aprobadores por departamento (desde CONTEXT.es.md):
--   revenue:    Tom Callahan (Revenue Cycle & Billing)
--   clinical:   Dr. Marcus Reid (Clinical Operations)
--   compliance: Claire Whitfield (Compliance & Data Governance)
--
-- Árbitro fijo: Dra. Sandra Okonkwo (CEO)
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
        'borrador_completo',
        'esperando_aprobacion',
        'terminado'
    ));


-- ── 2. rfp_approval_requests: solicitudes de aprobación por departamento ───

CREATE TABLE IF NOT EXISTS public.rfp_approval_requests (
    id BIGSERIAL PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES public.rfp_tickets(ticket_id) ON DELETE CASCADE,
    department_id TEXT NOT NULL,
    draft_content TEXT NOT NULL,
    iteration INTEGER NOT NULL DEFAULT 0,
    approver_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'changes_requested')),
    response_note TEXT,
    reviewed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rfp_approval_requests_ticket_dept_idx
    ON public.rfp_approval_requests (ticket_id, department_id);

CREATE INDEX IF NOT EXISTS rfp_approval_requests_status_idx
    ON public.rfp_approval_requests (status);


-- ── 3. rfp_part3_state: checkpointer persistente de la Parte 3 ────────────

CREATE TABLE IF NOT EXISTS public.rfp_part3_state (
    ticket_id TEXT PRIMARY KEY REFERENCES public.rfp_tickets(ticket_id) ON DELETE CASCADE,
    state_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ── 4. rfp_trazabilidad: ejecución de cada nodo ───────────────────────────

CREATE TABLE IF NOT EXISTS public.rfp_trazabilidad (
    id BIGSERIAL PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES public.rfp_tickets(ticket_id) ON DELETE CASCADE,
    node_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    input_summary TEXT,
    output_summary TEXT,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rfp_trazabilidad_ticket_idx
    ON public.rfp_trazabilidad (ticket_id);

CREATE INDEX IF NOT EXISTS rfp_trazabilidad_timestamp_idx
    ON public.rfp_trazabilidad (timestamp DESC);


-- ── 5. rfp_conflicts: conflictos detectados y resueltos ────────────────────

CREATE TABLE IF NOT EXISTS public.rfp_conflicts (
    id BIGSERIAL PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES public.rfp_tickets(ticket_id) ON DELETE CASCADE,
    conflict_type TEXT NOT NULL,
    departments JSONB NOT NULL DEFAULT '[]'::jsonb,
    description TEXT,
    resolved_by TEXT NOT NULL DEFAULT 'Dra. Sandra Okonkwo',
    resolution TEXT,
    resolved_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS rfp_conflicts_ticket_idx
    ON public.rfp_conflicts (ticket_id);


-- ── 6. rfp_final_documents: documento final consolidado ────────────────────

CREATE TABLE IF NOT EXISTS public.rfp_final_documents (
    ticket_id TEXT PRIMARY KEY REFERENCES public.rfp_tickets(ticket_id) ON DELETE CASCADE,
    content TEXT NOT NULL,
    approved_by JSONB NOT NULL DEFAULT '[]'::jsonb,
    conflicts_resolved JSONB NOT NULL DEFAULT '[]'::jsonb,
    generated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- ── 7. RLS ─────────────────────────────────────────────────────────────────

ALTER TABLE public.rfp_approval_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.rfp_part3_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.rfp_trazabilidad ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.rfp_conflicts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.rfp_final_documents ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO service_role;