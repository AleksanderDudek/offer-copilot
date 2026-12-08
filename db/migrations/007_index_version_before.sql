-- specs/009 review: bump the index version BEFORE each statement instead of after it. A writer then takes the
-- kb_state row lock before any row lock of the profile and graph tables, so two writers (a profile delete through
-- the API and a CLI ingest) queue on kb_state instead of each holding a row the other needs (lock-order deadlock).
-- The bump still commits or rolls back with the statement's transaction.

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['documents', 'chunks', 'kg_entities', 'kg_relations', 'kg_communities', 'skill_taxonomy']
    LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS %I ON %I', t || '_bump_kb_version', t);
        EXECUTE format(
            'CREATE TRIGGER %I BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON %I '
            'FOR EACH STATEMENT EXECUTE FUNCTION bump_kb_version()',
            t || '_bump_kb_version', t
        );
    END LOOP;
END
$$;
