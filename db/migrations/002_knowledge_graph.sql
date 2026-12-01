-- Knowledge graph (GraphRAG) in plain tables, traversed with recursive CTEs.

CREATE TABLE skill_taxonomy (
    alias     text PRIMARY KEY,               -- lower-cased alias, e.g. 'k8s'
    canonical text NOT NULL,                  -- e.g. 'Kubernetes'
    parent    text,                           -- canonical name of the broader skill, e.g. 'LangChain'
    source    text NOT NULL DEFAULT 'seed' CHECK (source IN ('seed', 'llm'))
);
CREATE INDEX skill_taxonomy_canonical_idx ON skill_taxonomy (lower(canonical));
CREATE INDEX skill_taxonomy_parent_idx ON skill_taxonomy (lower(parent));

-- Per-chunk extraction cache: only new or changed chunks are sent to the extractor again.
CREATE TABLE kg_extractions (
    chunk_id     uuid PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    content_hash text NOT NULL,
    extractor    text NOT NULL,
    result       jsonb NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE kg_entities (
    id                 uuid PRIMARY KEY,
    type               text NOT NULL CHECK (type IN ('Skill','Technology','Project','Achievement','Role','Company','Domain')),
    name               text NOT NULL,
    canonical_name     text NOT NULL,
    aliases            text[] NOT NULL DEFAULT '{}',
    description        text NOT NULL DEFAULT '',
    evidence_chunk_ids uuid[] NOT NULL CHECK (cardinality(evidence_chunk_ids) > 0),
    embedding          vector,
    embedding_model    text,
    community_id       int,
    UNIQUE (type, canonical_name)
);
CREATE INDEX kg_entities_canonical_idx ON kg_entities (lower(canonical_name));

CREATE TABLE kg_relations (
    id                 uuid PRIMARY KEY,
    src                uuid NOT NULL REFERENCES kg_entities(id) ON DELETE CASCADE,
    dst                uuid NOT NULL REFERENCES kg_entities(id) ON DELETE CASCADE,
    type               text NOT NULL CHECK (type IN ('USED_IN','DEMONSTRATES','PART_OF','WORKED_AT','HAD_ROLE','RELATED_TO','SUBSKILL_OF')),
    weight             real NOT NULL DEFAULT 1.0,
    -- extracted = stated in a chunk; taxonomy / similarity = derived between two grounded entities
    origin             text NOT NULL DEFAULT 'extracted' CHECK (origin IN ('extracted','taxonomy','similarity')),
    evidence_chunk_ids uuid[] NOT NULL CHECK (cardinality(evidence_chunk_ids) > 0),
    UNIQUE (src, dst, type),
    CHECK (src <> dst)
);
CREATE INDEX kg_relations_src_idx ON kg_relations (src);
CREATE INDEX kg_relations_dst_idx ON kg_relations (dst);

CREATE TABLE kg_communities (
    id              int PRIMARY KEY,
    level           int NOT NULL DEFAULT 0,
    title           text NOT NULL DEFAULT '',
    summary         text NOT NULL,
    entity_ids      uuid[] NOT NULL,
    members_hash    text NOT NULL,
    embedding       vector,
    embedding_model text
);

-- LLM entity-resolution verdicts, so ambiguous pairs are decided once.
CREATE TABLE kg_resolution_cache (
    pair_key   text PRIMARY KEY,
    same       boolean NOT NULL,
    canonical  text,
    created_at timestamptz NOT NULL DEFAULT now()
);
