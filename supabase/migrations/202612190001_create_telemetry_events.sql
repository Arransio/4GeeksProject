CREATE TABLE IF NOT EXISTS public.telemetry_events (
    event_id text PRIMARY KEY,
    "timestamp" timestamptz NOT NULL,
    session_id text NOT NULL,
    user_id text NOT NULL,
    event_type text NOT NULL,
    schema_version text NOT NULL,
    request_id text NOT NULL,
    tags jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS telemetry_events_timestamp_idx
    ON public.telemetry_events ("timestamp");

CREATE INDEX IF NOT EXISTS telemetry_events_event_type_idx
    ON public.telemetry_events (event_type);

CREATE INDEX IF NOT EXISTS telemetry_events_tags_gin_idx
    ON public.telemetry_events USING gin (tags jsonb_path_ops);

ALTER TABLE public.telemetry_events ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.telemetry_events FROM anon, authenticated;
GRANT INSERT ON TABLE public.telemetry_events TO service_role;

CREATE OR REPLACE FUNCTION public.reject_telemetry_event_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'telemetry_events is append-only; % is not allowed', TG_OP
        USING ERRCODE = '55000';
END;
$$;

DROP TRIGGER IF EXISTS telemetry_events_immutable ON public.telemetry_events;
CREATE TRIGGER telemetry_events_immutable
    BEFORE UPDATE OR DELETE ON public.telemetry_events
    FOR EACH ROW
    EXECUTE FUNCTION public.reject_telemetry_event_mutation();
