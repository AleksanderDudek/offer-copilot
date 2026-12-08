"""Langfuse scores over its public REST API (feedback: the human decision on a run, eval results).

Traces themselves go through OpenTelemetry (``agentkit.tracing.tracer``); this is only for the score endpoint,
so the Langfuse SDK is not a runtime dependency. Verified against self-hosted Langfuse 4.94
(``deploy/observability/langfuse.compose.yml``): ``POST /api/public/scores`` with one JSON object → 200 ``{id}``.
Scoring never fails the caller: errors are logged and reported as ``None``.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

import httpx

from agentkit.tracing.tracer import TracingConfig, tracing_config

log = logging.getLogger(__name__)

ScoreType = Literal["NUMERIC", "CATEGORICAL", "BOOLEAN"]


class LangfuseScores:
    def __init__(self, config: TracingConfig, client: httpx.AsyncClient | None = None) -> None:
        if not (config.langfuse_public_key and config.langfuse_secret_key):
            raise ValueError("Langfuse scores need LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY")
        self.url = f"{config.langfuse_base_url}/api/public/scores"
        self.auth = (config.langfuse_public_key, config.langfuse_secret_key)
        self.client = client

    @classmethod
    def from_config(cls, config: TracingConfig | None = None) -> LangfuseScores | None:
        """A client when traces go to Langfuse, else None (scores without traces are useless)."""
        cfg = config or tracing_config()
        return cls(cfg) if cfg.exporter == "langfuse" else None

    async def score(
        self,
        name: str,
        value: float | str,
        *,
        data_type: ScoreType,
        trace_id: str | None = None,
        session_id: str | None = None,
        comment: str | None = None,
    ) -> str | None:
        """Create one score on a trace or a session; returns its id, or None on any failure."""
        if not (trace_id or session_id):
            raise ValueError("a score needs a trace_id or a session_id")
        body: dict[str, Any] = {"name": name, "value": value, "dataType": data_type}
        if trace_id:
            body["traceId"] = trace_id
        if session_id:
            body["sessionId"] = session_id
        if comment:
            body["comment"] = comment[:500]
        try:
            if self.client is not None:
                r = await self.client.post(self.url, json=body, auth=self.auth, timeout=10)
            else:
                async with httpx.AsyncClient(timeout=10) as c:
                    r = await c.post(self.url, json=body, auth=self.auth)
            r.raise_for_status()
            data = r.json() if r.content else {}
            return str(data.get("id")) if isinstance(data, dict) and data.get("id") else None
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("langfuse score failed", extra={"score": name, "error": repr(exc)[:300]})
            return None
