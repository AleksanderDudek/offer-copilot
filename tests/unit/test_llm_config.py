import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from agentkit.llm import provider_features
from agentkit.llm.capabilities import assert_valid, validate_models_config
from agentkit.llm.config import ConfigError, ModelsConfig, load_models_config, parse_override
from app.config import APP_TASKS
from app.config import ROOT

REAL = ROOT / "config" / "models.yaml"


@pytest.fixture
def real_cfg() -> ModelsConfig:
    return load_models_config(REAL)


def test_real_config_is_valid_for_every_profile(real_cfg: ModelsConfig) -> None:
    env = {"ANTHROPIC_API_KEY": "x"}
    issues = validate_models_config(real_cfg, env=env, include_all_profiles=True)
    assert [i for i in issues if i.level == "error"] == []
    assert set(APP_TASKS) <= set(real_cfg.tasks)


def test_missing_key_is_a_warning_not_an_error(real_cfg: ModelsConfig) -> None:
    issues = validate_models_config(real_cfg, env={})
    assert issues and all(i.level == "warning" for i in issues)
    assert {i.message for i in issues} == {"ANTHROPIC_API_KEY is not set"}
    assert_valid(real_cfg, env={})  # does not raise


def test_layering_profile_env_request(real_cfg: ModelsConfig) -> None:
    base = real_cfg.task("matching", env={})
    assert base.model == "anthropic:claude-sonnet-5-5"
    assert real_cfg.task("matching", "cheap", env={}).model == "anthropic:claude-haiku-5-5"
    env = {"MODEL__MATCHING": "anthropic:claude-opus-5-5"}
    assert real_cfg.task("matching", "cheap", env=env).model == "anthropic:claude-opus-5-5"
    t = real_cfg.task(
        "matching", "cheap", overrides={"matching": "ollama:llama3|anthropic:claude-haiku-5-5"}, env=env
    )
    assert t.model == "ollama:llama3"
    assert t.fallbacks == ("anthropic:claude-haiku-5-5",)
    # Other fields survive the override
    assert t.requires == base.requires


def test_override_replaces_fallbacks(real_cfg: ModelsConfig) -> None:
    t = real_cfg.task("writing", overrides={"writing": "anthropic:claude-haiku-5-5"}, env={})
    assert t.fallbacks == ()


def test_local_profile_is_fully_offline(real_cfg: ModelsConfig) -> None:
    for t in real_cfg.effective_tasks("local", env={}).values():
        assert t.model.startswith("ollama:")
        assert t.fallbacks == ()


@pytest.mark.parametrize(
    ("overrides", "profile"),
    [({"nope": "anthropic:claude-haiku-5-5"}, None), ({}, "missing-profile")],
)
def test_unknown_task_or_profile_rejected(
    real_cfg: ModelsConfig, overrides: dict[str, str], profile: str | None
) -> None:
    with pytest.raises(ConfigError):
        real_cfg.effective_tasks(profile, overrides, env={})


def test_env_override_for_unknown_task_rejected(real_cfg: ModelsConfig) -> None:
    with pytest.raises(ConfigError):
        real_cfg.effective_tasks(env={"MODEL__FOO": "anthropic:claude-haiku-5-5"})


def test_parse_override() -> None:
    assert parse_override(" a:x | b:y ") == ("a:x", ("b:y",))
    with pytest.raises(ConfigError):
        parse_override("no-provider")


def test_requires_checked_against_model_and_fallbacks(real_cfg: ModelsConfig) -> None:
    # A local wildcard model has no `tools` capability, so it cannot serve `matching`.
    issues = validate_models_config(
        real_cfg, overrides={"matching": "ollama:llama3"}, env={"ANTHROPIC_API_KEY": "x"}
    )
    errs = [i for i in issues if i.level == "error"]
    assert len(errs) == 1 and errs[0].task == "matching" and "tools" in errs[0].message
    with pytest.raises(ConfigError, match="matching"):
        assert_valid(real_cfg, overrides={"matching": "ollama:llama3"}, env={})


def test_model_not_in_catalog(real_cfg: ModelsConfig) -> None:
    issues = validate_models_config(real_cfg, overrides={"review": "openai:gpt-unknown"}, env={})
    assert any(i.level == "error" and "catalog" in i.message for i in issues)


def test_wildcard_catalog(real_cfg: ModelsConfig) -> None:
    assert real_cfg.spec_for("ollama:anything:7b") is not None
    assert real_cfg.spec_for("ollama:qwen3.5:2b") is real_cfg.models["ollama:qwen3.5:2b"]
    assert real_cfg.spec_for("openai:not-listed") is None


def test_claude_55_gets_effort_but_never_temperature(real_cfg: ModelsConfig) -> None:
    task = real_cfg.task("writing", env={})
    assert task.temperature == 0.4
    spec = real_cfg.spec_for(task.model)
    assert spec is not None
    kw = provider_features.chat_model_kwargs("anthropic", task, spec)
    assert "temperature" not in kw
    assert kw["effort"] == "medium"
    assert kw["max_tokens"] == task.max_tokens


def test_local_model_gets_temperature(real_cfg: ModelsConfig) -> None:
    task = real_cfg.task("writing", "local", env={})
    spec = real_cfg.spec_for(task.model)
    assert spec is not None
    kw = provider_features.chat_model_kwargs("ollama", task, spec)
    assert kw["temperature"] == 0.4
    assert kw["reasoning"] is False


def test_structured_method_avoids_forced_tool_choice_on_anthropic() -> None:
    assert provider_features.structured_output_method("anthropic") == "json_schema"


def test_prompt_caching_marks_long_system_prompt(real_cfg: ModelsConfig) -> None:
    spec = real_cfg.models["anthropic:claude-sonnet-5-5"]
    long_sys = SystemMessage(content="x" * provider_features.CACHE_MIN_CHARS)
    out = provider_features.prepare_messages([long_sys, HumanMessage("hi")], "anthropic", spec)
    assert isinstance(out[0].content, list)
    assert out[0].content[0]["cache_control"] == {"type": "ephemeral"}
    short = provider_features.prepare_messages([SystemMessage("short")], "anthropic", spec)
    assert short[0].content == "short"
    other = provider_features.prepare_messages([long_sys], "openai", spec)
    assert isinstance(other[0].content, str)
