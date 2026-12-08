"""Guardrail settings from ``config/guardrails.yaml`` (path overridable with ``GUARDRAILS_CONFIG_PATH``)."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from app.config import ROOT

PiiKind = Literal["email", "phone", "pesel", "iban", "profile_url"]


class InputConfig(BaseModel):
    max_offer_chars: int = Field(40_000, ge=1000, le=40_000)  # offer_block's own cap is 40 000


class InjectionConfig(BaseModel):
    enabled: bool = True
    threshold: float = Field(2.0, gt=0)
    model_check: bool = True
    model_benign_confidence: float = Field(0.7, ge=0, le=1)
    # The model check may clear only scores up to this and never these rules (hidden_text: invisible text that
    # reads as an instruction).
    model_clear_max_score: float = Field(3.0, gt=0)
    never_cleared: list[str] = Field(
        default_factory=lambda: [
            "override_instructions",
            "override_instructions_pl",
            "role_markers",
            "hidden_text",
        ]
    )
    action: Literal["neutralize", "block", "flag"] = "neutralize"


class PresidioConfig(BaseModel):
    """Person-name detection with Microsoft Presidio (``engine: presidio``; optional, not in the lock file)."""

    model_config = ConfigDict(frozen=True)  # hashable: the analyzer is cached per configuration

    language: str = "en"
    model: str = "en_core_web_lg"  # spaCy model for ``language``; Polish: pl_core_news_lg
    min_score: float = Field(0.6, ge=0, le=1)


class PiiConfig(BaseModel):
    enabled: bool = True
    # regex: contact data only. presidio: regex + person names found by Presidio's NER.
    engine: Literal["regex", "presidio"] = "regex"
    presidio: PresidioConfig = Field(default_factory=PresidioConfig)
    kinds: list[PiiKind] = Field(default=["email", "phone", "pesel", "iban", "profile_url"])
    skip_providers: list[str] = Field(default_factory=lambda: ["ollama", "vllm", "azure"])
    restore_foreign_for: list[str] = Field(default_factory=lambda: ["guardrail_check", "supervisor"])


class OutputConfig(BaseModel):
    foreign_contacts: Literal["block", "flag"] = "block"


class GuardrailsConfig(BaseModel):
    input: InputConfig = Field(default_factory=InputConfig)
    injection: InjectionConfig = Field(default_factory=InjectionConfig)
    pii: PiiConfig = Field(default_factory=PiiConfig)
    output: OutputConfig = Field(default_factory=OutputConfig)


def load_guardrails_config(path: Path | None = None) -> GuardrailsConfig:
    p = path or Path(os.environ.get("GUARDRAILS_CONFIG_PATH") or ROOT / "config" / "guardrails.yaml")
    if not p.exists():
        return GuardrailsConfig()
    return GuardrailsConfig.model_validate(yaml.safe_load(p.read_text(encoding="utf-8")) or {})


@lru_cache(maxsize=1)
def get_guardrails_config() -> GuardrailsConfig:
    return load_guardrails_config()
