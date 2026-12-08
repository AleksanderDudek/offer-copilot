from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel

from agentkit.llm import (
    AllModelsFailedError,
    BudgetExceededError,
    budget_scope,
    get_model,
    get_runnable,
    get_structured,
    get_text,
    get_tool_caller,
    summarize_usage,
)
from agentkit.llm.config import ModelsConfig
from agentkit.llm.fake import FakeChatModel
from agentkit.llm.registry import MissingCredentialsError, build_chat_model, get_task_config
from agentkit.llm.structured import extract_json, is_retryable
from agentkit.llm.usage import compute_cost
from agentkit.tracing import bind_emitter


class Answer(BaseModel):
    value: int
    label: str


class StatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


MSGS = [SystemMessage("sys"), HumanMessage("q")]


async def test_native_structured_success_records_usage(fakes: dict[str, FakeChatModel]) -> None:
    fakes["primary"].responder = [{"value": 1, "label": "a"}]
    events: list[tuple[str, dict[str, Any]]] = []
    with bind_emitter(lambda t, d: events.append((t, d)), run_id="r1"):
        res = await get_structured("review", Answer).ainvoke(MSGS)
    assert res.value == Answer(value=1, label="a")
    assert res.model_id == "fake:primary"
    [u] = res.usage
    assert (u.provider, u.model, u.fallback_index, u.ok) == ("fake", "primary", 0, True)
    # 1000 in * $1/M + 200 out * $2/M
    assert u.cost_usd == pytest.approx(0.0014)
    assert events[0][0] == "llm_called" and events[0][1]["task"] == "review"


async def test_fallback_after_simulated_429(fakes: dict[str, FakeChatModel]) -> None:
    fakes["primary"].fail_with = [StatusError(429)]
    fakes["backup"].responder = [{"value": 2, "label": "b"}]
    events: list[str] = []
    with bind_emitter(lambda t, d: events.append(t)):
        res = await get_structured("review", Answer).ainvoke(MSGS)
    assert res.value.value == 2
    [u] = res.usage
    assert u.fallback_index == 1 and u.model == "backup"
    assert "StatusError" in u.errors[0]
    assert events == ["llm_fallback", "llm_called"]


async def test_a_fallback_records_a_cut_error(fakes: dict[str, FakeChatModel]) -> None:
    """A validation error quotes the model's output: the event, the log and the trace keep 300 characters of it."""
    long = StatusError(503)
    long.args = ("HTTP 503 " + "the model said: Senior engineer at ACME, Warsaw. " * 30,)
    fakes["primary"].fail_with = [long]
    fakes["backup"].responder = [{"value": 2, "label": "b"}]
    errors: list[str] = []
    with bind_emitter(lambda t, d: errors.append(d["error"]) if t == "llm_fallback" else None):
        await get_structured("review", Answer).ainvoke(MSGS)
    [error] = errors
    model, _, rest = error.partition(": ")
    assert model.startswith("fake:") and len(rest) == 300 and rest.startswith("StatusError: HTTP 503")


async def test_timeout_and_5xx_are_retryable_400_is_not(fakes: dict[str, FakeChatModel]) -> None:
    assert is_retryable(StatusError(503)) and is_retryable(TimeoutError())
    assert not is_retryable(StatusError(400))
    fakes["primary"].fail_with = [StatusError(400)]
    with pytest.raises(StatusError):
        await get_structured("review", Answer).ainvoke(MSGS)


async def test_refusal_falls_back_and_bills_the_refused_attempt(fakes: dict[str, FakeChatModel]) -> None:
    fakes["primary"].responder = [AIMessage(content="", response_metadata={"stop_reason": "refusal"})]
    fakes["backup"].responder = [{"value": 3, "label": "c"}]
    res = await get_structured("review", Answer).ainvoke(MSGS)
    assert res.value.value == 3
    assert [u.ok for u in res.usage] == [False, True]
    assert "RefusalError" in res.usage[1].errors[0]


async def test_native_parse_failure_is_repaired_once(fakes: dict[str, FakeChatModel]) -> None:
    fakes["primary"].responder = ["not json at all", '```json\n{"value": 4, "label": "d"}\n```']
    res = await get_structured("review", Answer).ainvoke(MSGS)
    assert res.value.value == 4
    assert res.usage[0].input_tokens == 2000  # both paid calls are counted
    repair_prompt = fakes["primary"].calls[1]["messages"][-1].content
    assert "did not validate" in repair_prompt


async def test_json_mode_for_models_without_structured_output(fakes: dict[str, FakeChatModel]) -> None:
    fakes["json-only"].responder = ['{"value": "oops"}', 'Sure: {"value": 5, "label": "e"}']
    res = await get_structured("review", Answer, profile="jsononly").ainvoke(MSGS)
    assert res.value.value == 5 and res.model_id == "fake:json-only"
    first_call = fakes["json-only"].calls[0]["messages"]
    assert "<json_schema>" in first_call[-1].content


async def test_json_mode_gives_up_then_falls_back(fakes: dict[str, FakeChatModel]) -> None:
    fakes["json-only"].responder = ["nope", "still nope"]
    fakes["backup"].responder = [{"value": 6, "label": "f"}]
    res = await get_structured("review", Answer, profile="jsononly").ainvoke(MSGS)
    assert res.value.value == 6
    assert [u.ok for u in res.usage] == [False, True]


async def test_all_models_failed(fakes: dict[str, FakeChatModel]) -> None:
    fakes["primary"].fail_with = [StatusError(529)]
    fakes["backup"].fail_with = [TimeoutError("slow")]
    with pytest.raises(AllModelsFailedError) as info:
        await get_structured("review", Answer).ainvoke(MSGS)
    assert len(info.value.errors) == 2


async def test_request_override_selects_model_exactly(fakes: dict[str, FakeChatModel]) -> None:
    fakes["backup"].responder = [{"value": 7, "label": "g"}]
    res = await get_structured("review", Answer, overrides={"review": "fake:backup"}).ainvoke(MSGS)
    assert res.model_id == "fake:backup"
    assert fakes["primary"].calls == []


async def test_messages_builder_receives_provider(fakes: dict[str, FakeChatModel]) -> None:
    seen: list[str] = []

    def build(provider: str) -> list[Any]:
        seen.append(provider)
        return MSGS

    fakes["primary"].responder = ["hello"]
    res = await get_text("writing").ainvoke(build)
    assert res.value == "hello" and seen == ["fake"]


async def test_budget_is_enforced(fakes: dict[str, FakeChatModel]) -> None:
    fakes["primary"].responder = ["one", "two"]
    with budget_scope(limit_usd=0.001) as budget:
        await get_text("writing").ainvoke(MSGS)
        assert budget.spent_usd == pytest.approx(0.0014)
        with pytest.raises(BudgetExceededError):
            await get_text("writing").ainvoke(MSGS)


async def test_tool_caller_binds_tools(fakes: dict[str, FakeChatModel]) -> None:
    call = AIMessage(content="", tool_calls=[{"name": "search", "args": {"query": "x"}, "id": "t1"}])
    fakes["primary"].responder = [call]
    res = await get_tool_caller("matching", tools=[{"name": "search"}]).ainvoke(MSGS)
    assert res.value.tool_calls[0]["name"] == "search"
    assert fakes["primary"].calls[-1]["tools"] == [{"name": "search"}]
    assert fakes["primary"].bound_tools is None  # binding does not leak into later calls


def test_get_model_and_runnable(fakes: dict[str, FakeChatModel]) -> None:
    assert get_model("review") is fakes["primary"]
    runnable = get_runnable("review")
    assert type(runnable).__name__ == "RunnableWithFallbacks"


def test_real_provider_client_is_built_without_network(fake_config: ModelsConfig) -> None:
    task = get_task_config("matching", overrides={"matching": "anthropic:claude-sonnet-5-5"})
    model = build_chat_model("anthropic:claude-sonnet-5-5", task, env={"ANTHROPIC_API_KEY": "sk-test"})
    assert type(model).__name__ == "ChatAnthropic"
    assert getattr(model, "temperature", None) is None
    with pytest.raises(MissingCredentialsError):
        build_chat_model("anthropic:claude-sonnet-5-5", task.model_copy(update={"max_tokens": 1}), env={})


def test_cost_with_cache_tokens(fake_config: ModelsConfig) -> None:
    spec = fake_config.models["anthropic:claude-sonnet-5-5"]
    # 10k input of which 8k cache reads and 1k cache writes, 1k output
    cost = compute_cost(spec, 10_000, 1_000, cache_read=8_000, cache_write=1_000)
    assert cost == pytest.approx((1_000 * 2.0 + 8_000 * 0.1 + 1_000 * 2.5 + 1_000 * 10.0) / 1e6)


def test_summarize_usage(fake_config: ModelsConfig) -> None:
    from app.models.schemas import UsageRecord

    recs = [
        UsageRecord(
            task="a", provider="p", model="m", input_tokens=10, output_tokens=1, cost_usd=0.5, latency_ms=10
        ),
        UsageRecord(
            task="a", provider="p", model="n", input_tokens=5, output_tokens=2, cost_usd=0.25, latency_ms=5
        ),
        UsageRecord(task="b", provider="p", model="m", cost_usd=1.0).model_dump(mode="json"),
    ]
    s = summarize_usage(recs)
    assert s["total"]["calls"] == 3 and s["total"]["cost_usd"] == pytest.approx(1.75)
    assert s["by_task"]["a"]["calls"] == 2
    assert s["by_model"]["p:m"]["cost_usd"] == pytest.approx(1.5)


def test_extract_json() -> None:
    assert extract_json('noise {"a": {"b": 1}} trailing') == {"a": {"b": 1}}
    with pytest.raises(ValueError):
        extract_json("no braces")
