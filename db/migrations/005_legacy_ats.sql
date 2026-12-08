-- v3 stage 8 (specs/006-mcp-documents-and-legacy-ats): tables owned by mcp-legacy-ats.

-- One row per imported export file (by content hash): importing the same file again is a no-op that returns
-- the stored report.
CREATE TABLE legacy_ats_imports (
    file_sha256 text PRIMARY KEY,
    path        text NOT NULL,
    source      text NOT NULL,          -- file:///… or sftp://user@host:port/dir (never a password)
    rows_total  int  NOT NULL CHECK (rows_total >= 0),
    inserted    int  NOT NULL CHECK (inserted >= 0),
    updated     int  NOT NULL CHECK (updated >= 0),
    unchanged   int  NOT NULL CHECK (unchanged >= 0),
    rejected    int  NOT NULL CHECK (rejected >= 0),
    rejected_rows jsonb NOT NULL DEFAULT '[]'::jsonb,   -- [{line, reason}] (capped), no row content
    imported_at timestamptz NOT NULL DEFAULT now()
);

-- Latest known status per offer reference, already mapped by the anti-corruption layer. A row changes only when
-- its content hash differs and the change is not older than what is stored (an old export cannot roll back).
CREATE TABLE legacy_ats_statuses (
    offer_ref        text PRIMARY KEY,
    status           text NOT NULL CHECK (status IN ('draft','sent','interview','rejected','offer')),
    status_code      text NOT NULL,
    status_label     text NOT NULL,
    position         text,
    updated_on       date,
    recruiter_note   text,
    row_hash         text NOT NULL,
    source           text NOT NULL CHECK (source IN ('soap', 'csv')),
    last_file_sha256 text REFERENCES legacy_ats_imports(file_sha256) ON DELETE SET NULL,
    synced_at        timestamptz NOT NULL DEFAULT now()
);
