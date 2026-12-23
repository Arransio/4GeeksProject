-- rfp_tickets: máquina de estados del pipeline de admisión de RFPs
--
-- Estados:
--   analizando      → el pipeline está procesando el documento
--   descartado      → el clasificador determinó que no es una RFP válida
--   analisis_completo → análisis terminado, listo para handoff (Parte 2)
--
-- El sistema usa el status para gestionar reintentos y visibilidad en UI.
-- Un ticket descartado puede re-procesarse manualmente si se corrige el PDF.

CREATE TABLE IF NOT EXISTS public.rfp_tickets (
    ticket_id TEXT PRIMARY KEY,
    rfp_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'analizando'
        CHECK (status IN ('analizando', 'descartado', 'analisis_completo')),
    raw_pdf_path TEXT NOT NULL,
    error_message TEXT,
    rejection_reason TEXT,
    classification_summary JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rfp_tickets_status_idx
    ON public.rfp_tickets (status);

CREATE INDEX IF NOT EXISTS rfp_tickets_created_at_idx
    ON public.rfp_tickets (created_at DESC);


-- rfp_metadata: datos estructurados extraídos de la RFP
-- Cada ticket puede tener 0 o 1 fila de metadata (0 si descartado antes de extraer)

CREATE TABLE IF NOT EXISTS public.rfp_metadata (
    ticket_id TEXT PRIMARY KEY REFERENCES public.rfp_tickets(ticket_id) ON DELETE CASCADE,
    client_name TEXT,
    client_country TEXT,
    program_type TEXT,
    covered_population TEXT,
    deadline DATE,
    budget_range_low NUMERIC(12, 2),
    budget_range_high NUMERIC(12, 2),
    currency TEXT DEFAULT 'USD',
    source_language TEXT DEFAULT 'en',
    readability_flesch REAL,
    readability_dale_chall REAL,
    word_count INTEGER,
    extracted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- rfp_department_sections: análisis por departamento
-- Cada ticket tiene N filas (una por departamento identificado)

CREATE TABLE IF NOT EXISTS public.rfp_department_sections (
    id BIGSERIAL PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES public.rfp_tickets(ticket_id) ON DELETE CASCADE,
    department_id TEXT NOT NULL,
    key_aspects JSONB NOT NULL DEFAULT '[]'::jsonb,
    contains_phi BOOLEAN NOT NULL DEFAULT FALSE,
    summary TEXT,
    confidence REAL DEFAULT 0.0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rfp_department_sections_ticket_idx
    ON public.rfp_department_sections (ticket_id);

CREATE INDEX IF NOT EXISTS rfp_department_sections_dept_idx
    ON public.rfp_department_sections (department_id);


-- rfp_compliance_flags: alertas de compliance detectadas por el pipeline

CREATE TABLE IF NOT EXISTS public.rfp_compliance_flags (
    id BIGSERIAL PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES public.rfp_tickets(ticket_id) ON DELETE CASCADE,
    flag_type TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'warning'
        CHECK (severity IN ('info', 'warning', 'critical')),
    description TEXT NOT NULL,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rfp_compliance_flags_ticket_idx
    ON public.rfp_compliance_flags (ticket_id);


-- rfp_dlq: dead-letter-queue para fallos en el pipeline de RFP
-- Similar a task_dlq pero específico para este dominio

CREATE TABLE IF NOT EXISTS public.rfp_dlq (
    id BIGSERIAL PRIMARY KEY,
    ticket_id TEXT NOT NULL,
    pipeline_stage TEXT NOT NULL,
    error_message TEXT NOT NULL,
    error_detail JSONB,
    failed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- RLS: solo service_role puede escribir; lectura autenticada para la UI

ALTER TABLE public.rfp_tickets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.rfp_metadata ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.rfp_department_sections ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.rfp_compliance_flags ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.rfp_dlq ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO service_role;


-- Trigger: actualizar updated_at automáticamente en rfp_tickets

CREATE OR REPLACE FUNCTION public.update_rfp_ticket_timestamp()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS rfp_tickets_updated_at ON public.rfp_tickets;
CREATE TRIGGER rfp_tickets_updated_at
    BEFORE UPDATE ON public.rfp_tickets
    FOR EACH ROW
    EXECUTE FUNCTION public.update_rfp_ticket_timestamp();