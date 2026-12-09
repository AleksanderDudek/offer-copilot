-- specs/015 (Azure adapters), ADR 0019: the profile index version an external search index (Azure AI Search) was
-- last synced at. NULL until the first sync; /health reports the index as `behind` while it is below `version`,
-- and the retention sweep and the next ingest sync again. Set together with a version bump in one statement
-- (ProfileRepository.mark_search_synced), so caches keyed by the version drop results ranked by the old index.

ALTER TABLE kb_state ADD COLUMN search_synced_version bigint;
