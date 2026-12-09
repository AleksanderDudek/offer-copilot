"""Application settings (environment + .env). Secrets are read from the environment only."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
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


# Profile document types ingest reads (retrieval.parsers.SUPPORTED_SUFFIXES; a test keeps them equal).
PROFILE_EXTENSIONS = frozenset({".md", ".markdown", ".txt", ".pdf", ".docx"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        protected_namespaces=(),
    )

    database_url: str = "postgresql://copilot:copilot@localhost:5433/copilot"
    apply_migrations: bool = True
    # GET /readyz (specs/014): how long the readiness probe waits for the database before answering 503
    readyz_timeout_s: float = Field(default=2.0, gt=0)
    # ... and how long its answer is reused: probes need no key, so a burst of them costs one query
    readyz_cache_s: float = Field(default=1.0, ge=0, le=10)

    models_config_path: Path = ROOT / "config" / "models.yaml"
    model_profile: str | None = None
    # Providers a model may come from, comma-separated ("azure": every call stays in the tenant); empty = any
    model_providers: str | None = None
    prompts_dir: Path = ROOT / "prompts"
    prompts_config_path: Path = ROOT / "config" / "prompts.yaml"

    # Overrides `embeddings.model` from models.yaml (tests and CI use "hash:256": offline, deterministic).
    embeddings_model: str | None = None
    fastembed_cache_dir: Path = ROOT / ".cache" / "fastembed"

    profile_dir: Path = ROOT / "data" / "profile"
    profile_example_dir: Path = ROOT / "data" / "profile.example"
    taxonomy_path: Path = ROOT / "data" / "taxonomy" / "skills.yaml"
    # Uploaded offers: BLOB_STORE=local keeps them under uploads_dir; azure puts them in a Blob Storage container
    # (AZURE_STORAGE_*, retrieval/azure/settings.py, docs/azure.md). Profile documents stay in the profile folder.
    blob_store: Literal["local", "azure"] = "local"
    uploads_dir: Path = ROOT / "data" / "uploads"
    # The web UI (specs/011): the static export of web/ (`pnpm build`). Served at `/` when it holds an index.html;
    # otherwise `/` serves the bundled single-page UI (app/api/static).
    web_dir: Path = ROOT / "web" / "out"

    mcp_transport: Literal["stdio", "streamable_http"] = "stdio"
    mcp_offers_url: str = "http://localhost:8101/mcp"
    mcp_profile_kb_url: str = "http://localhost:8102/mcp"
    mcp_tracker_url: str = "http://localhost:8103/mcp"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8100
    # Shared bearer token for the MCP servers' HTTP transport (servers require it, the API sends it).
    mcp_auth_token: SecretStr | None = None

    # --- API access (specs/007) ---
    # "id:key,id2:key2" (a bare key gets the id "default"). Empty: local mode — only LOCAL_NETWORKS clients that
    # address the API by a LOCAL_HOSTS name are served.
    api_keys: SecretStr | None = None
    local_networks: str = "127.0.0.0/8,::1/128"
    local_hosts: str = "localhost,127.0.0.1,::1"
    rate_limit_reads_per_minute: int = Field(default=600, ge=1)
    rate_limit_writes_per_minute: int = Field(default=30, ge=1)
    # GraphQL (specs/010): schema introspection for clients and tools (unset: on in local mode, off with API keys);
    # GraphiQL is served in local mode only.
    graphql_introspection: bool | None = None
    redis_url: str | None = None  # rate limits (and caches) shared across processes; memory when unset
    # Tool-result caches in the MCP servers (ADR 0014): auto = Redis when REDIS_URL is set, else process memory.
    cache_backend: Literal["auto", "redis", "memory", "none"] = "auto"
    profile_cache_ttl_s: int = Field(default=3600, ge=1)  # search / graph_search / global_search
    offer_cache_ttl_s: int = Field(default=3600, ge=1)  # fetch_offer pages
    upload_max_bytes: int = Field(default=10_000_000, ge=1)
    # Retention (0 = keep forever): finished runs, audit rows; the sweep also drops unused offer uploads.
    retention_days: int = Field(default=0, ge=0)
    audit_retention_days: int = Field(default=0, ge=0)
    retention_sweep_hours: float = Field(default=24.0, ge=0)
    # Re-index after a profile change made through the API: the rules extractor costs nothing. "auto"/"llm" build a
    # richer graph with the kg_extraction task (POST /admin/rebuild-index?extractor=llm does it on demand).
    profile_rebuild_extractor: Literal["auto", "llm", "rules"] = "rules"
    max_cost_per_rebuild_usd: float = Field(default=1.0, ge=0)  # per re-index pass; 0 = no LLM calls
    # Host headers the HTTP transport accepts besides loopback, comma-separated, "name:*" = any port
    # (DNS-rebinding protection). Empty: protection off for non-loopback binds; the bearer token still applies.
    mcp_allowed_hosts: str = ""

    offers_allowed_domains: str = (
        "justjoin.it,nofluffjobs.com,pracuj.pl,theprotocol.it,bulldogjob.pl,rocketjobs.pl,solid.jobs,"
        "linkedin.com,greenhouse.io,lever.co,ashbyhq.com,workable.com,smartrecruiters.com,"
        "teamtailor.com,recruitee.com"
    )
    offers_max_bytes: int = 2_000_000
    offers_timeout_s: float = 15.0

    # mcp-legacy-ats (a standalone MCP server for agents; the run graph does not call it): the simulated old ATS
    # (compose profile `legacy`). SOAP endpoint + nightly CSV export, either
    # file:///abs/dir or sftp://user@host:port/dir. known_hosts "none" turns host key checks off (local mock only).
    legacy_ats_soap_url: str = "http://localhost:8180/ats"
    legacy_ats_export_url: str = (ROOT / "deploy" / "legacy" / "export").as_uri()
    legacy_ats_sftp_password: SecretStr | None = None
    legacy_ats_sftp_known_hosts: str | None = None
    legacy_ats_timeout_s: float = Field(default=10.0, gt=0)

    max_cost_per_run_usd: float = Field(default=1.5, ge=0)
    graph_recursion_limit: int = 40
    max_human_revisions: int = 3
    matching_batch_size: int = Field(
        default=12, ge=0
    )  # requirements per parallel assessment call; 0 = one call

    # Bearer token for /admin/* (re-index, retention). Empty = admin endpoints disabled; 16+ characters otherwise.
    admin_token: SecretStr | None = None
    log_level: str = "INFO"
    log_json: bool = True

    @property
    def allowed_domains(self) -> list[str]:
        return [d.strip().lower() for d in self.offers_allowed_domains.split(",") if d.strip()]

    @property
    def effective_profile_dir(self) -> Path:
        """Real profile if it holds at least one document, otherwise the committed example profile."""
        if self.profile_dir.is_dir() and any(
            p.is_file() and p.suffix.lower() in PROFILE_EXTENSIONS and not p.name.startswith(".")
            for p in self.profile_dir.rglob("*")
        ):
            return self.profile_dir
        return self.profile_example_dir

    @field_validator("admin_token", mode="before")
    @classmethod
    def _admin_token(cls, v: object) -> object:
        raw = v.get_secret_value() if isinstance(v, SecretStr) else v
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return None  # ADMIN_TOKEN= in .env means "disabled"
        if isinstance(raw, str) and len(raw.strip()) < 16:
            raise ValueError(
                "ADMIN_TOKEN must be at least 16 characters (python -c 'import secrets; print(secrets.token_urlsafe(32))')"
            )
        return raw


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
        model_providers=s.model_providers,
        embeddings_model=s.embeddings_model,
        fastembed_cache_dir=s.fastembed_cache_dir,
    )


# agentkit reads its settings from this application's settings, so both always agree.
set_settings_provider(_agentkit_settings)
declare_tasks(APP_TASKS)
