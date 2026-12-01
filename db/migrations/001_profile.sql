-- Candidate knowledge base: documents and their chunks (hybrid RAG).
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE documents (
    id            uuid PRIMARY KEY,
    path          text NOT NULL UNIQUE,
    title         text NOT NULL,
    doc_type      text NOT NULL DEFAULT 'note',
    metadata      jsonb NOT NULL DEFAULT '{}'::jsonb,
    content       text NOT NULL,
    content_hash  text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

-- Chunk ids are deterministic (uuid5 of path + chunk text hash), so an unchanged chunk keeps its id
-- across re-ingests and the knowledge-graph provenance that points at it stays valid.
-- The embedding column is dimensionless on purpose: the embedding model is swappable and a single
-- person's profile (hundreds of chunks) is searched exactly, without an ANN index.
CREATE TABLE chunks (
    id              uuid PRIMARY KEY,
    doc_id          uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ord             int  NOT NULL,
    heading         text NOT NULL DEFAULT '',
    text            text NOT NULL,
    content_hash    text NOT NULL,
    embedding       vector,
    embedding_model text,
    -- 'simple' config: the profile mixes Polish and English, and stemming either would hurt the other.
    tsv             tsvector GENERATED ALWAYS AS (to_tsvector('simple', heading || ' ' || text)) STORED
);
CREATE INDEX chunks_doc_idx ON chunks (doc_id, ord);
CREATE INDEX chunks_tsv_idx ON chunks USING gin (tsv);
