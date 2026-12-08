"""Provider-neutral records produced by the model layer."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(UTC)


class UsageRecord(BaseModel):
    task: str
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    fallback_index: int = Field(default=0, description="0 = primary model answered.")
    ok: bool = Field(
        default=True, description="False for a paid attempt that was discarded (refusal, bad output)."
    )
    estimated: bool = Field(
        default=False,
        description="True when the provider reported no token counts (a stream without usage): counts are "
        "estimated from the text (4 characters ≈ 1 token) so the budget is still charged.",
    )
    errors: list[str] = Field(default_factory=list, description="Errors from models tried before this one.")
    prompts: list[str] = Field(default_factory=list, description="Prompt versions sent (name@version).")
    trace_id: str | None = Field(default=None, description="Trace this call belongs to, when tracing is on.")
    ts: datetime = Field(default_factory=utcnow)
