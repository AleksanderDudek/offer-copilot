"""Application settings (environment + .env). Secrets are read from the environment only."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from agentkit.settings import AgentkitSettings, declare_tasks, set_settings_provider

ROOT = Path(__file__).resolve().parent.parent

# Every task the application code calls; `models.yaml` must configure each of them.
APP_TASKS: tuple[str, ...] = (
    "supervisor",
    "offer_extraction",
    "matching",
    "writing",
    "review",
    "kg_extraction",
    "entity_resolution",
    "community_summary",
    "guardrail_check",
    "judge",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        protected_namespaces=(),
    )

    database_url: str = "postgresql://copilot:copilot@localhost:5433/copilot"
    apply_migrations: bool = True

    models_config_path: Path = ROOT / "config" / "models.yaml"
    model_profile: str | None = None
    prompts_dir: Path = ROOT / "prompts"
    prompts_config_path: Path = ROOT / "config" / "prompts.yaml"

    # Overrides `embeddings.model` from models.yaml (tests and CI use "hash:256": offline, deterministic).
    embeddings_model: str | None = None
    fastembed_cache_dir: Path = ROOT / ".cache" / "fastembed"

    profile_dir: Path = ROOT / "data" / "profile"
    profile_example_dir: Path = ROOT / "data" / "profile.example"
    taxonomy_path: Path = ROOT / "data" / "taxonomy" / "skills.yaml"

    mcp_transport: Literal["stdio", "streamable_http"] = "stdio"
    mcp_offers_url: str = "http://localhost:8101/mcp"
    mcp_profile_kb_url: str = "http://localhost:8102/mcp"
    mcp_tracker_url: str = "http://localhost:8103/mcp"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8100

    offers_allowed_domains: str = (
        "justjoin.it,nofluffjobs.com,pracuj.pl,theprotocol.it,bulldogjob.pl,rocketjobs.pl,solid.jobs,"
        "linkedin.com,greenhouse.io,lever.co,ashbyhq.com,workable.com,smartrecruiters.com,"
        "teamtailor.com,recruitee.com"
    )
    offers_max_bytes: int = 2_000_000
    offers_timeout_s: float = 15.0

    max_cost_per_run_usd: float = Field(default=1.5, ge=0)
    graph_recursion_limit: int = 40
    max_human_revisions: int = 3

    admin_token: str | None = None
    log_level: str = "INFO"
    log_json: bool = True

    @property
    def allowed_domains(self) -> list[str]:
        return [d.strip().lower() for d in self.offers_allowed_domains.split(",") if d.strip()]

    @property
    def effective_profile_dir(self) -> Path:
        """Real profile if present, otherwise the committed example profile."""
        if self.profile_dir.is_dir() and any(self.profile_dir.glob("*.md")):
            return self.profile_dir
        return self.profile_example_dir


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def _agentkit_settings() -> AgentkitSettings:
    s = get_settings()
    return AgentkitSettings(
        root=ROOT,
        models_config_path=s.models_config_path,
        prompts_dir=s.prompts_dir,
        prompts_config_path=s.prompts_config_path,
        model_profile=s.model_profile,
        embeddings_model=s.embeddings_model,
        fastembed_cache_dir=s.fastembed_cache_dir,
    )


# agentkit reads its settings from this application's settings, so both always agree.
set_settings_provider(_agentkit_settings)
declare_tasks(APP_TASKS)
