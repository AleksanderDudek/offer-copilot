"""The ``azure`` model provider: Microsoft Foundry's OpenAI v1 endpoint with an API key or Microsoft Entra ID, the
``azure`` profile and ``MODEL_PROVIDERS`` (specs/015 T2: AC1-AC4). The endpoint is a fake behind httpx2's transport
(the OpenAI SDK's HTTP stack): no key, no account, no network."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel

from agentkit.llm import provider_features
from agentkit.llm.agents import TaskAgent
from agentkit.llm.capabilities import credentials_problem, has_credentials, validate_models_config
from agentkit.llm.config import ConfigError, ModelsConfig, load_models_config, set_models_config
from agentkit.llm.registry import (
    MissingCredentialsError,
    build_chat_model,
    build_pydantic_ai_model,
    clear_cache,
    get_task_config,
)
from agentkit.llm.structured import get_structured
from app.config import ROOT

ENDPOINT = "https://contoso-ai.openai.azure.com/openai/v1/"
COMPLETIONS = f"{ENDPOINT}chat/completions"
KEY = "azure-key-0123456789"
TOKEN = "entra-token-abcdef"
SCOPE = "https://ai.azure.com/.default"


class Verdict(BaseModel):
    ok: bool
    reason: str


def completion(content: dict[str, Any], model: str = "gpt-5.4-mini") -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1_765_000_000,
        "model": model,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(content)},
            }
        ],
        "usage": {
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "total_tokens": 1200,
            "prompt_tokens_details": {"cached_tokens": 400},
        },
    }


class FakeCredential:
    """A sync ``TokenCredential``: counts token requests and records the scopes asked for."""

    def __init__(self) -> None:
        self.scopes: list[tuple[str, ...]] = []

    def get_token(self, *scopes: str, **kwargs: Any) -> Any:
        from azure.core.credentials import AccessToken

        self.scopes.append(scopes)
        return AccessToken(TOKEN, int(time.time()) + 3600)


@pytest.fixture
def shipped_config(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModelsConfig]:
    """The repository's config/models.yaml, the Azure endpoint set, no Azure key, no other provider key."""
    for name in ("MODEL_PROFILE", "AZURE_AI_API_KEY", "MODEL_PROVIDERS", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AZURE_AI_ENDPOINT", ENDPOINT)
    cfg = load_models_config(ROOT / "config" / "models.yaml")
    set_models_config(cfg)
    clear_cache()
    provider_features.clear_token_providers()
    yield cfg
    set_models_config(None)
    clear_cache()
    provider_features.clear_token_providers()


class FakeFoundry:
    """Answers ``POST <endpoint>chat/completions`` for every httpx2 client (LangChain's and Pydantic AI's)."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.answer: dict[str, Any] = completion({"ok": True, "reason": "fits"})

    async def handle(self, request: httpx2.Request) -> httpx2.Response:  # replaces the transport's method
        assert str(request.url) == COMPLETIONS, request.url
        await request.aread()
        self.requests.append(request)
        return httpx2.Response(200, json=self.answer, request=request)

    @property
    def last(self) -> httpx2.Request:
        return self.requests[-1]


@pytest.fixture
def foundry(monkeypatch: pytest.MonkeyPatch) -> FakeFoundry:
    fake = FakeFoundry()
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", fake.handle)
    return fake


@pytest.fixture
def entra(monkeypatch: pytest.MonkeyPatch) -> FakeCredential:
    cred = FakeCredential()
    monkeypatch.setattr(provider_features, "_entra_credential", lambda: cred)
    return cred


# --- AC3: the profile and the catalog ------------------------------------------------------------------


def test_the_azure_profile_runs_every_task_on_azure_models(shipped_config: ModelsConfig) -> None:
    tasks = shipped_config.effective_tasks("azure")
    allowed = {"azure:gpt-5.4-mini", "azure:gpt-5.4", "azure:gpt-5.5"}
    for name, task in tasks.items():
        assert set(task.candidates) <= allowed, (name, task.candidates)  # no fallback leaves Azure
        spec = shipped_config.spec_for(task.model)
        assert spec is not None and task.requires <= spec.caps, name
    assert tasks["judge"].model != tasks["writing"].model  # the judge grades another model's work
    issues = validate_models_config(shipped_config, profile="azure", env={"AZURE_AI_ENDPOINT": ENDPOINT})
    assert not [i for i in issues if i.level == "error"], issues


def test_the_azure_catalog_has_dated_prices_and_no_temperature(shipped_config: ModelsConfig) -> None:
    text = (ROOT / "config" / "models.yaml").read_text(encoding="utf-8")
    assert re.search(r"Azure.*prices.*20\d\d-\d\d-\d\d", text), "the Azure prices name their source and date"
    for model_id in ("azure:gpt-5.4-mini", "azure:gpt-5.4", "azure:gpt-5.5"):
        spec = shipped_config.models[model_id]
        assert "temperature" not in spec.caps  # GPT-5 reasoning deployments accept only the default
        assert {"tools", "structured_output", "effort"} <= spec.caps
        assert spec.price_in > 0 and spec.price_out > spec.price_in and spec.price_cache_read is not None


def test_the_chart_ships_the_same_models_file() -> None:
    chart = ROOT / "deploy" / "helm" / "offer-copilot" / "files" / "config" / "models.yaml"
    assert chart.read_bytes() == (ROOT / "config" / "models.yaml").read_bytes()


# --- AC1: API key --------------------------------------------------------------------------------------


async def test_a_key_call_reaches_the_v1_endpoint_and_is_billed(
    shipped_config: ModelsConfig, foundry: FakeFoundry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_AI_API_KEY", KEY)
    result = await get_structured("review", Verdict, profile="azure").ainvoke(
        [("system", "Review the letter."), ("human", "Dear team ...")]
    )
    assert result.value == Verdict(ok=True, reason="fits")
    request = foundry.last
    assert request.headers["authorization"] == f"Bearer {KEY}" and "api-key" not in request.headers
    assert "api-version" not in str(request.url)
    body = json.loads(request.content)
    assert body["model"] == "gpt-5.4-mini" and "temperature" not in body
    assert "max_completion_tokens" in body and "max_tokens" not in body
    assert body["response_format"]["type"] == "json_schema"
    (usage,) = result.usage
    assert (
        (usage.provider, usage.model) == ("azure", "gpt-5.4-mini")
        and usage.input_tokens == 1000
        and usage.output_tokens == 200
    )
    spec = shipped_config.models["azure:gpt-5.4-mini"]
    expected = (600 * spec.price_in + 400 * (spec.price_cache_read or 0) + 200 * spec.price_out) / 1e6
    assert usage.cost_usd == pytest.approx(expected)


async def test_a_pydantic_ai_agent_uses_the_same_endpoint_and_key(
    shipped_config: ModelsConfig, foundry: FakeFoundry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_AI_API_KEY", KEY)
    foundry.answer = completion({"ok": False, "reason": "gap"})
    agent: TaskAgent[None, Verdict] = TaskAgent("review", Verdict, deps_type=type(None))
    result = await agent.run("Review this.", deps=None, profile="azure")
    assert result.value == Verdict(ok=False, reason="gap") and result.model_id == "azure:gpt-5.4-mini"
    assert foundry.last.headers["authorization"] == f"Bearer {KEY}"
    assert "temperature" not in json.loads(foundry.last.content)


# --- AC2: Microsoft Entra ID ---------------------------------------------------------------------------


async def test_without_a_key_each_request_carries_an_entra_token(
    shipped_config: ModelsConfig,
    foundry: FakeFoundry,
    entra: FakeCredential,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    task = get_structured("review", Verdict, profile="azure")
    first = await task.ainvoke([("human", "one")])
    await task.ainvoke([("human", "two")])
    assert [r.headers["authorization"] for r in foundry.requests] == [f"Bearer {TOKEN}"] * 2
    assert entra.scopes and set(entra.scopes) == {(SCOPE,)}
    agent: TaskAgent[None, Verdict] = TaskAgent("review", Verdict, deps_type=type(None))
    await agent.run("three", deps=None, profile="azure")
    assert foundry.last.headers["authorization"] == f"Bearer {TOKEN}"
    logged = "\n".join(r.getMessage() + json.dumps(r.__dict__, default=str) for r in caplog.records)
    assert TOKEN not in logged
    assert TOKEN not in first.usage[0].model_dump_json()


def test_an_entra_only_profile_counts_as_having_credentials(shipped_config: ModelsConfig) -> None:
    env = {"AZURE_AI_ENDPOINT": ENDPOINT}
    assert has_credentials(shipped_config, "azure:gpt-5.4", env)
    issues = validate_models_config(shipped_config, profile="azure", env=env)
    assert not [i for i in issues if "AZURE_AI_API_KEY" in i.message]  # /health shows no missing key


@pytest.mark.parametrize(
    ("env", "why"),
    [
        ({}, "AZURE_AI_ENDPOINT is not set"),
        ({"AZURE_AI_API_KEY": KEY}, "AZURE_AI_ENDPOINT is not set"),
        (
            {"AZURE_AI_ENDPOINT": "https://api.openai.com/v1/", "AZURE_AI_API_KEY": KEY},
            "must be an https URL",
        ),
        ({"AZURE_AI_ENDPOINT": "http://contoso-ai.openai.azure.com/openai/v1/"}, "must be an https URL"),
        ({"AZURE_AI_ENDPOINT": "https://openai.azure.com.example.net/v1/"}, "must be an https URL"),
    ],
)
def test_azure_never_falls_back_to_a_default_or_foreign_endpoint(
    shipped_config: ModelsConfig, env: dict[str, str], why: str
) -> None:
    """Without its endpoint the OpenAI client would call api.openai.com, and the azure provider skips
    pseudonymisation: refused before a client exists, and reported by the validation /health shows."""
    task = get_task_config("review", profile="azure")
    with pytest.raises(MissingCredentialsError, match=why):
        build_chat_model("azure:gpt-5.4-mini", task, env=env)
    with pytest.raises(MissingCredentialsError, match=why):
        build_pydantic_ai_model("azure:gpt-5.4-mini", task, env=env)
    assert not has_credentials(shipped_config, "azure:gpt-5.4-mini", env)
    issues = validate_models_config(shipped_config, profile="azure", env=env)
    assert any(why in i.message for i in issues)


def test_entra_without_the_sdk_is_reported_before_any_run(
    shipped_config: ModelsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provider_features, "entra_sdk_available", lambda: False)
    env = {"AZURE_AI_ENDPOINT": ENDPOINT}
    problem = credentials_problem(shipped_config, "azure:gpt-5.4", env)
    assert problem and "uv sync --extra azure" in problem and "AZURE_AI_API_KEY" in problem
    assert not has_credentials(shipped_config, "azure:gpt-5.4", env)
    assert has_credentials(
        shipped_config, "azure:gpt-5.4", {**env, "AZURE_AI_API_KEY": KEY}
    )  # a key needs no SDK


def test_runs_accept_the_entra_only_profile(shipped_config: ModelsConfig) -> None:
    from app.services.runs import RunManager

    manager = RunManager.__new__(RunManager)  # validate_models needs no pool or graph
    manager.validate_models("azure", {})


def test_without_the_extra_entra_id_names_it(
    shipped_config: ModelsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def blocked() -> Any:
        raise ImportError("No module named 'azure.identity'")

    monkeypatch.setattr(provider_features, "_import_token_provider", blocked)
    task = get_task_config("review", profile="azure")
    with pytest.raises(MissingCredentialsError, match=r"uv sync --extra azure"):
        build_chat_model("azure:gpt-5.4-mini", task, env={"AZURE_AI_ENDPOINT": ENDPOINT})
    with pytest.raises(MissingCredentialsError, match=r"uv sync --extra azure"):
        build_pydantic_ai_model("azure:gpt-5.4-mini", task, env={"AZURE_AI_ENDPOINT": ENDPOINT})


# --- AC4: allowed providers ----------------------------------------------------------------------------


def test_model_providers_refuses_any_other_provider(
    shipped_config: ModelsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.model_choice import check_model_choice

    monkeypatch.setenv("MODEL_PROVIDERS", "azure")
    monkeypatch.setattr("app.config.get_settings", _settings_with(model_providers="azure"))
    assert check_model_choice("azure", {}) == "azure"
    with pytest.raises(ConfigError, match=r"provider 'anthropic' is not allowed.*MODEL_PROVIDERS=azure"):
        check_model_choice("azure", {"writing": "anthropic:claude-sonnet-5-5"})
    with pytest.raises(ConfigError, match="not allowed"):
        check_model_choice("default", {})  # the default profile runs on Anthropic
    task = get_task_config("writing", overrides={"writing": "anthropic:claude-sonnet-5-5"})
    with pytest.raises(MissingCredentialsError, match="MODEL_PROVIDERS"):
        build_chat_model("anthropic:claude-sonnet-5-5", task, env={"ANTHROPIC_API_KEY": "sk-test"})


async def test_the_api_refuses_a_request_outside_the_allowed_providers(
    shipped_config: ModelsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.errors import install_error_handlers
    from app.services.model_choice import check_model_choice

    monkeypatch.setattr("app.config.get_settings", _settings_with(model_providers="azure"))
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    install_error_handlers(app)

    @app.get("/choose")
    def choose(profile: str) -> dict[str, str | None]:
        return {"profile": check_model_choice(profile, {})}

    with TestClient(app) as client:
        assert client.get("/choose", params={"profile": "azure"}).status_code == 200
        refused = client.get("/choose", params={"profile": "cheap"})
        assert refused.status_code == 422 and "MODEL_PROVIDERS" in refused.json()["detail"]


def test_start_up_refuses_a_default_configuration_outside_the_allowed_providers(
    shipped_config: ModelsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentkit.llm.capabilities import assert_valid

    monkeypatch.setattr("app.config.get_settings", _settings_with(model_providers="azure"))
    with pytest.raises(ConfigError, match="not allowed"):
        assert_valid(shipped_config, profile=None)
    assert_valid(shipped_config, profile="azure")


def _settings_with(**values: Any) -> Any:
    from app.config import Settings

    s = Settings(_env_file=None, **values)  # type: ignore[call-arg]
    return lambda: s


def test_the_sdk_check_answers_without_any_azure_package(monkeypatch: pytest.MonkeyPatch) -> None:
    """An image built without the extra has no ``azure`` namespace: ``find_spec("azure.identity")`` raises there."""
    import importlib.util

    def no_parent(name: str, package: str | None = None) -> None:
        raise ModuleNotFoundError(f"No module named {name.split('.')[0]!r}")

    monkeypatch.setattr(importlib.util, "find_spec", no_parent)
    assert provider_features.entra_sdk_available() is False
