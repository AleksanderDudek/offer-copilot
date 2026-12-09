# syntax=docker/dockerfile:1.7
# One image for the API, the three MCP servers and the bootstrap job (different commands in compose).

# uv installs the locked dependencies and is mounted for those steps only: the image runs without it, so a flaw in
# uv itself is not shipped (CVE-2026-115905 was one, in its zip crate).
FROM ghcr.io/astral-sh/uv:0.11.6 AS uv

# The web UI (web/, Next.js static export): built here, served by the API at / (specs/011, ADR 0009).
FROM node:24-slim AS web
ENV NEXT_TELEMETRY_DISABLED=1 \
    PNPM_HOME=/pnpm \
    PATH="/pnpm:$PATH"
RUN corepack enable
WORKDIR /web
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
RUN --mount=type=cache,id=pnpm,target=/pnpm/store pnpm install --frozen-lockfile
COPY web/ ./
RUN pnpm build

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    FASTEMBED_CACHE_DIR=/models \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Optional extras of pyproject.toml, comma- or space-separated: `--build-arg EXTRAS=azure` adds the Azure SDKs
# (specs/015, docs/azure.md). Empty by default: the default image carries none of them.
ARG EXTRAS=""

# Dependencies first (cached layer), then the project itself.
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    extras=""; for e in $(echo "$EXTRAS" | tr ',' ' '); do extras="$extras --extra $e"; done; \
    uv sync --frozen --no-dev --no-install-project $extras
COPY . .
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    extras=""; for e in $(echo "$EXTRAS" | tr ',' ' '); do extras="$extras --extra $e"; done; \
    uv sync --frozen --no-dev $extras

# Optional: bake the embedding model in (`--build-arg PRELOAD_EMBEDDINGS=1`), so pods need neither the download nor
# a writable cache; the Helm chart's `embeddings.preloaded` points FASTEMBED_CACHE_DIR at it (specs/014).
ARG PRELOAD_EMBEDDINGS=0
RUN if [ "$PRELOAD_EMBEDDINGS" = "1" ]; then \
      mkdir -p /opt/models && \
      FASTEMBED_CACHE_DIR=/opt/models HF_HOME=/tmp/hf python -c "import asyncio; from agentkit.llm.embeddings import get_embedder; asyncio.run(get_embedder().embed_query('warm-up'))" && \
      chmod -R a+rX /opt/models && rm -rf /tmp/hf; \
    fi

RUN useradd --create-home --uid 1000 app && mkdir -p /models /app/data/profile /app/data/uploads && chown -R app /models /app
# The web UI is copied after the chown: root-owned and read-only to the app, so a compromised process cannot
# rewrite the pages (and their CSP hashes) it serves.
COPY --from=web --chown=root:root /web/out /app/web/out
USER app

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=4).status == 200 else 1)"
CMD ["uvicorn", "app.main:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8000", "--ws-max-size", "1048576"]
