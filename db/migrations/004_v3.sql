-- v3 (specs/001-audit-log-and-v3-schema): audit log, uploads, chunking strategy, run mode.

-- Who did what, when. Rows hold ids, statuses and counts — never CV, message or offer text — so the
-- trail can outlive the run or profile it describes (no foreign key on run_id on purpose).
CREATE TABLE audit_log (
    id        bigserial PRIMARY KEY,
    ts        timestamptz NOT NULL DEFAULT now(),
    actor     text NOT NULL,   -- user | agent | system (stage 11 adds api-key ids)
    action    text NOT NULL,   -- e.g. application.status_changed, run.decision
    entity    text NOT NULL,   -- application | run | profile | upload
    entity_id text,
    run_id    text,
    trace_id  text,
    details   jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX audit_log_entity_idx ON audit_log (entity, entity_id, ts DESC);
CREATE INDEX audit_log_ts_idx ON audit_log (ts DESC);
CREATE INDEX audit_log_run_idx ON audit_log (run_id) WHERE run_id IS NOT NULL;

-- Append-only: no UPDATE ever; DELETE only through prune_audit_log() (retention).
CREATE FUNCTION audit_log_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'audit_log is append-only';
    END IF;
    IF coalesce(current_setting('offer_copilot.audit_prune', true), '') <> 'on' THEN
        RAISE EXCEPTION 'audit_log rows are deleted only by prune_audit_log()';
    END IF;
    RETURN OLD;
END $$;

CREATE TRIGGER audit_log_guard BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_guard();

CREATE FUNCTION prune_audit_log(keep_days int) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
    removed bigint;
BEGIN
    IF keep_days < 1 THEN
        RAISE EXCEPTION 'keep_days must be >= 1';
    END IF;
    PERFORM set_config('offer_copilot.audit_prune', 'on', true);
    DELETE FROM audit_log WHERE ts < now() - make_interval(days => keep_days);
    GET DIAGNOSTICS removed = ROW_COUNT;
    PERFORM set_config('offer_copilot.audit_prune', 'off', true);
    RETURN removed;
END $$;

-- Uploaded files (offers and profile documents). Bytes live in a BlobStore; this is the index.
CREATE TABLE uploads (
    id           text PRIMARY KEY,          -- the file_ref clients pass around
    filename     text NOT NULL,
    content_type text NOT NULL,
    size_bytes   bigint NOT NULL CHECK (size_bytes >= 0),
    sha256       text NOT NULL,
    purpose      text NOT NULL CHECK (purpose IN ('offer', 'profile')),
    blob_uri     text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX uploads_sha_idx ON uploads (purpose, sha256);

-- Which chunking strategy produced a chunk: /health warns when it differs from config (reindex needed).
ALTER TABLE chunks ADD COLUMN chunk_strategy text NOT NULL DEFAULT 'markdown_headers';

-- Quick check (analysis + matching, then a triage decision) vs the full run; file uploads; trace link.
ALTER TABLE runs
    ADD COLUMN mode     text NOT NULL DEFAULT 'full' CHECK (mode IN ('full', 'quick')),
    ADD COLUMN file_ref text REFERENCES uploads(id) ON DELETE SET NULL,
    ADD COLUMN trace_id text;
ALTER TABLE runs DROP CONSTRAINT runs_status_check;
ALTER TABLE runs ADD CONSTRAINT runs_status_check CHECK (
    status IN ('running', 'awaiting_triage', 'awaiting_approval', 'done', 'rejected', 'stopped', 'error')
);
CREATE INDEX runs_status_idx ON runs (status, updated_at);
