"""specs/009 AC1–AC3 in the model layer: streamed free text reaches a listener restored, whitespace-aligned and
coalesced; the result and the usage are what a non-streamed call gives; fallback and missing usage are handled."""

from __future__ import annotations

import re
from typing import Any

import httpx
import pytest
from langchain_core.messages import HumanMessage

from agentkit.context.redaction import redaction_scope
from agentkit.llm import get_text
from agentkit.llm.fake import FakeChatModel
from agentkit.llm.streaming import DeltaBuffer

PLACEHOLDER = re.compile(r"\[[A-Z_]+_\d+\]|\[[A-Z_]*$")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class SwapRedactor:
    """Pseudonymises one address the way ``app/guardrails/pii.py`` does: ``[EMAIL_1]`` out, the address back."""

    def redact(self, text: str) -> str:
        return text.replace("jan@example.com", "[EMAIL_1]")

    def restore(self, text: str, task: str) -> str:
        return text.replace("[EMAIL_1]", "jan@example.com")


def collect() -> tuple[list[tuple[str, int]], Any]:
    out: list[tuple[str, int]] = []
    return out, lambda text, attempt: out.append((text, attempt))


def test_buffer_holds_a_split_placeholder_until_it_is_whole() -> None:
    out, on_delta = collect()
    buf = DeltaBuffer(on_delta, 0, lambda t: SwapRedactor().restore(t, "writing"), interval_s=0)
    for piece in ["Write to [EM", "AIL_", "1] or", " call."]:
        buf.feed(piece)
    buf.flush()
    assert "".join(t for t, _ in out) == "Write to jan@example.com or call."
    assert not any(PLACEHOLDER.search(t) for t, _ in out)
    assert all(t[-1].isspace() for t, _ in out[:-1])  # every release but the last ends on whitespace


def test_buffer_coalesces_releases() -> None:
    out, on_delta = collect()
    clock = Clock()
    buf = DeltaBuffer(on_delta, 2, interval_s=0.1, clock=clock)
    for i in range(10):
        buf.feed(f"word{i} ")
        clock.now += 0.03
    buf.flush()
    assert len(out) <= 4 and "".join(t for t, _ in out) == "".join(f"word{i} " for i in range(10))
    assert {a for _, a in out} == {2}


async def test_streamed_text_equals_the_result_and_is_restored(fakes: dict[str, FakeChatModel]) -> None:
    fakes["primary"].responder = "<cv>\n# Jan\nContact: [EMAIL_1]\n</cv>\n<message>Dear team, ...</message>"
    out, on_delta = collect()
    with redaction_scope(SwapRedactor()):
        res = await get_text("writing").ainvoke(
            [HumanMessage("my address is jan@example.com")], on_delta=on_delta
        )
    streamed = "".join(t for t, _ in out)
    assert streamed == res.value and "jan@example.com" in streamed
    assert not any("[EMAIL" in t for t, _ in out)
    assert "[EMAIL_1]" in fakes["primary"].calls[0]["messages"][0].text  # the provider saw the placeholder
    (u,) = res.usage
    assert (u.input_tokens, u.output_tokens, u.estimated) == (1000, 200, False)  # the stream's own counts


async def test_fallback_mid_stream_starts_a_new_attempt(fakes: dict[str, FakeChatModel]) -> None:
    fakes["primary"].responder = "first words that will be dropped"
    fakes["primary"].fail_mid_stream = [httpx.ConnectError("connection reset")]
    fakes["backup"].responder = "the fallback answer"
    out, on_delta = collect()
    res = await get_text("writing").ainvoke([HumanMessage("x")], on_delta=on_delta)
    assert res.value == "the fallback answer" and res.model_id == "fake:backup"
    assert {a for _, a in out} <= {0, 1}
    assert "".join(t for t, a in out if a == 1) == "the fallback answer"
    (u,) = res.usage  # as for a non-streamed call: the fallback's tokens, the primary's error noted
    assert u.fallback_index == 1 and "ConnectError" in u.errors[0]


async def test_stream_without_usage_is_charged_an_estimate(fakes: dict[str, FakeChatModel]) -> None:
    fakes["primary"].responder = "x" * 400
    fakes["primary"].stream_usage = False
    res = await get_text("writing").ainvoke([HumanMessage("y" * 800)], on_delta=lambda t, a: None)
    (u,) = res.usage
    assert u.estimated is True and u.input_tokens == 200 and u.output_tokens == 100 and u.cost_usd > 0


async def test_without_a_listener_nothing_streams(fakes: dict[str, FakeChatModel]) -> None:
    fakes["primary"].responder = "plain"
    fakes["primary"].stream_usage = False  # would be estimated if it streamed
    res = await get_text("writing").ainvoke([HumanMessage("x")])
    assert res.value == "plain" and res.usage[0].estimated is False


@pytest.mark.parametrize("text", ["", "   ", "one", "a b\n\nc\td "])
def test_buffer_releases_everything_in_order(text: str) -> None:
    out, on_delta = collect()
    buf = DeltaBuffer(on_delta, 0, interval_s=0)
    for ch in text:
        buf.feed(ch)
    buf.flush()
    assert "".join(t for t, _ in out) == text


async def test_real_pseudonymizer_streams_restored_and_counts_each_removal_once(
    fakes: dict[str, FakeChatModel],
) -> None:
    """The streamed text is restored by the real guardrail: the candidate's own address comes back, the recruiter's
    is removed, and one removal is reported once although the stream and the final text are both restored."""
    from agentkit.context import wrap_untrusted
    from app.guardrails.config import PiiConfig
    from app.guardrails.pii import REMOVED as CONTACT_REMOVED
    from app.guardrails.pii import Pseudonymizer

    fakes[
        "primary"
    ].responder = "<cv>\nContact: [EMAIL_1]\n</cv>\n<message>Dear team, write to [EMAIL_2] ok</message>"
    p = Pseudonymizer(PiiConfig())
    offer = wrap_untrusted("Send CVs to rec@acme.com", "untrusted_offer")
    out, on_delta = collect()
    with redaction_scope(p):
        res = await get_text("writing").ainvoke(
            [HumanMessage(f"me: ala@example.com\n{offer}")], on_delta=on_delta
        )
    streamed = "".join(t for t, _ in out)
    assert streamed == res.value
    assert "ala@example.com" in streamed and "rec@acme.com" not in streamed and CONTACT_REMOVED in streamed
    removed = [e for e in p.events("writer") if e.action == "removed"]
    assert len(removed) == 1 and removed[0].count == 1
