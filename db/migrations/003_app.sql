-- Runs, their event log (SSE replay survives restarts) and the application tracker.

CREATE TABLE runs (
    id              text PRIMARY KEY,
    input           text NOT NULL,
    status          text NOT NULL DEFAULT 'running'
                    CHECK (status IN ('running','awaiting_approval','done','rejected','error')),
    model_profile   text,
    model_overrides jsonb NOT NULL DEFAULT '{}'::jsonb,
    options         jsonb NOT NULL DEFAULT '{}'::jsonb,
    title           text,
    company         text,
    match_score     int,
    cost_usd        double precision NOT NULL DEFAULT 0,
    error           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX runs_created_idx ON runs (created_at DESC);

CREATE TABLE run_events (
    id     bigserial PRIMARY KEY,
    run_id text NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    seq    int  NOT NULL,
    type   text NOT NULL,
    data   jsonb NOT NULL DEFAULT '{}'::jsonb,
    ts     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, seq)
);

CREATE TABLE applications (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id            text,
    offer_url         text,
    -- normalised URL, or a hash of title+company for pasted offers: saving the same offer twice
    -- updates the existing entry instead of creating a duplicate
    offer_fingerprint text NOT NULL UNIQUE,
    title             text NOT NULL,
    company           text,
    status            text NOT NULL DEFAULT 'draft'
                      CHECK (status IN ('draft','sent','interview','rejected','offer')),
    match_score       int,
    cv_markdown       text NOT NULL,
    recruiter_message text NOT NULL,
    offer             jsonb NOT NULL DEFAULT '{}'::jsonb,
    notes             text NOT NULL DEFAULT '',
    status_history    jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX applications_status_idx ON applications (status, updated_at DESC);
