-- specs/015 review: the search index is a copy of `chunks`, so it is behind only when documents or chunks changed
-- since its last sync. A graph build or a taxonomy seed moves `version` (the caches' key) but not `chunks_version`.
-- Before this, every graph build after a sync showed the index as behind and made the sweep re-upload every chunk.
ALTER TABLE kb_state ADD COLUMN chunks_version bigint NOT NULL DEFAULT 1;

-- search_synced_version now records a chunks_version: forget the old values (the next ingest or sweep syncs again)
UPDATE kb_state SET search_synced_version = NULL;

CREATE OR REPLACE FUNCTION bump_kb_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- one statement either way: a writer still takes the kb_state row lock before any other (migration 007)
    IF TG_TABLE_NAME IN ('documents', 'chunks') THEN
        UPDATE kb_state SET version = version + 1, chunks_version = chunks_version + 1, changed_at = now();
    ELSE
        UPDATE kb_state SET version = version + 1, changed_at = now();
    END IF;
    RETURN NULL;
END
$$;
