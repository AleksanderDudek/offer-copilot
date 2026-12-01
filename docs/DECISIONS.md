# Decisions

Choices made while building that the spec leaves open or that deliberately deviate from it.
Newest last. Each entry: what, why.

1. **Postgres on host port 5433, bound to 127.0.0.1.** Avoids clashing with a local Postgres on 5432;
   nothing in the stack listens on public interfaces by default.
2. **Real profile is git-ignored; a fictional demo profile lives in `data/profile.example/`.** Ingest uses
   `data/profile/` when it has `*.md` files and falls back to the example otherwise, so a fresh clone works.
