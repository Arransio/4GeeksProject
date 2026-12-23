-- job_runs: control de ejecuciones de procesos en segundo plano (nightly_export, etc.)
-- Cada fila representa una ejecución con su máquina de estados:
--   pending -> processing -> completed
--                        -> failed
--
-- El estado 'processing' actúa como distributed lock: una segunda instancia
-- que encuentre una fila processing para el mismo job_name aborta.
--
-- Idempotencia por (job_name, target_date): si existe un registro completed
-- para la combinación, el script no re-ejecuta.

CREATE TABLE IF NOT EXISTS public.job_runs (
    id BIGSERIAL PRIMARY KEY,
    job_name TEXT NOT NULL,
    target_date DATE NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS job_runs_job_name_target_date_idx
    ON public.job_runs (job_name, target_date);