# Decisions

Choices made while building that the spec leaves open or that deliberately deviate from it.
Newest last. Each entry: what, why.

1. **Postgres on host port 5433, bound to 127.0.0.1.** Avoids clashing with a local Postgres on 5432;
   nothing in the stack listens on public interfaces by default.
2. **Real profile is git-ignored; a fictional demo profile lives in `data/profile.example/`.** Ingest uses
   `data/profile/` when it has `*.md` files and falls back to the example otherwise, so a fresh clone works.
3. **Dimensionless `vector` column, exact search, no ANN index.** One person's profile is hundreds of chunks;
   an exact scan is milliseconds and lets the embedding model change without a schema migration. Rows carry
   `embedding_model`, and queries filter on it, so stale vectors are never compared with new ones.
4. **Deterministic chunk ids** (uuid5 of path + chunk hash): unchanged chunks keep their id across re-ingests,
   so graph provenance and the per-chunk extraction cache survive edits elsewhere in the document.
5. **Provenance is a database constraint**, not just a convention: entities and relations without
   `evidence_chunk_ids` cannot be inserted. Relations derived from the taxonomy or embedding similarity carry
   `origin` and the evidence of the two grounded entities they connect.
6. **Overall match score is computed, not generated.** The model scores each requirement; the headline number is
   a weighted average (nice-to-have = 0.3, transferable capped at 60, missing at 0), so it is stable and explainable.
7. **Tracker de-duplicates by offer fingerprint** (normalised URL, or title+company for pasted text): approving the
   same offer twice updates the entry instead of creating a second one.
