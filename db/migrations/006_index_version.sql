-- specs/009, ADR 0014: one version number for the profile index (documents, chunks, knowledge graph, taxonomy).
-- Every statement that writes one of those tables bumps it inside the writer's transaction, so the new version
-- becomes visible together with the new data. Caches key their entries by it (mcp-profile-kb): any ingest, graph
-- build, profile upload or delete makes older entries unreachable, whatever code path did the write.

CREATE TABLE kb_state (
    id boolean PRIMARY KEY DEFAULT true CHECK (id),  -- exactly one row
    version bigint NOT NULL DEFAULT 1,
    changed_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO kb_state DEFAULT VALUES;

CREATE FUNCTION bump_kb_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE kb_state SET version = version + 1, changed_at = now();
    RETURN NULL;
END
$$;

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['documents', 'chunks', 'kg_entities', 'kg_relations', 'kg_communities', 'skill_taxonomy']
    LOOP
        EXECUTE format(
            'CREATE TRIGGER %I AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON %I '
            'FOR EACH STATEMENT EXECUTE FUNCTION bump_kb_version()',
            t || '_bump_kb_version', t
        );
    END LOOP;
END
$$;
