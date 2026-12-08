"""Run the copilot from the terminal (real models, real MCP servers over stdio).

    uv run python scripts/run_offer.py https://justjoin.it/job-offer/...      # stops at the approval step
    uv run python scripts/run_offer.py offer.txt --profile local               # a text file, local Ollama models
    uv run python scripts/run_offer.py offer.txt --approve                     # also save to the tracker
    uv run python scripts/run_offer.py offer.txt --override matching=anthropic:claude-opus-5-5
    cat offer.txt | uv run python scripts/run_offer.py -                      # offer text from stdin

Writes the full result (offer, match report, draft, review, usage) to --out (JSON) when given.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from agentkit.llm import budget_scope, summarize_usage
from agentkit.tracing import bind_emitter, setup_logging
from app.config import get_settings
from app.graph.builder import build_graph
from app.graph.checkpoint import make_serde
from app.graph.state import GraphContext
from app.mcp_client import MCPToolGateway, connections_from_settings

ICON = {"direct": "✅", "transferable": "🔁", "missing": "❌"}


def print_event(kind: str, data: dict[str, Any]) -> None:
    if kind == "node_started":
        print(f"\n▶ {data['node']}", flush=True)
    elif kind == "node_finished":
        extra = f"  error: {data['error']}" if data.get("error") else ""
        print(f"  ✓ {data['node']} {data['ms']} ms  ${data['cost_usd']:.4f}{extra}", flush=True)
    elif kind == "tool_called":
        status = "ok" if data["ok"] else f"ERROR {data.get('error', '')}"
        print(
            f"  · tool {data['server']}.{data['tool']}({json.dumps(data['args'], ensure_ascii=False)[:90]}) {data['ms']} ms {status}",
            flush=True,
        )
    elif kind == "llm_called":
        fb = f" [fallback #{data['fallback_index']}]" if data.get("fallback_index") else ""
        print(
            f"  · llm {data['task']} → {data['provider']}:{data['model']}{fb}  in {data['input_tokens']} / out {data['output_tokens']}  ${data['cost_usd']:.4f}  {data['latency_ms']} ms",
            flush=True,
        )
    elif kind == "llm_fallback":
        print(f"  ! {data['model']} failed, falling back: {data['error'][:120]}", flush=True)


def print_result(state: dict[str, Any]) -> None:
    if state.get("error"):
        print(f"\n✗ {state['error']}")
        return
    offer, match, draft, review = (
        state.get("offer"),
        state.get("match"),
        state.get("draft"),
        state.get("review"),
    )
    if offer:
        print(f"\n━━ {offer.title} @ {offer.company or '?'}  ({offer.work_mode}, {offer.language})")
    if match:
        print(f"━━ Match {match.overall_score}/100 — {match.summary}")
        for r in match.requirements:
            nice = " (nice)" if r.nice_to_have else ""
            path = (
                f"\n      path: {r.graph_path.render()}"
                if r.graph_path and r.status == "transferable"
                else ""
            )
            print(f"  {ICON[r.status]} {r.requirement}{nice}: {r.status} {r.score} — {r.rationale}{path}")
    if review:
        print(
            f"━━ Review round {review.round}: {'passed' if review.passed else 'issues'} (grounding {review.grounding_score})"
        )
        for i in review.issues:
            quote = f' — "{i.quote}"' if i.quote else ""
            print(f"  - [{i.severity}/{i.category}] {i.message}{quote}")
    if draft:
        print(
            f"━━ Draft v{draft.revision}\n{draft.cv_markdown}\n\n━━ Message ({draft.message_words} words)\n{draft.recruiter_message}"
        )
    usage = summarize_usage(state.get("usage", []))
    print(f"\n━━ Cost ${usage['total']['cost_usd']:.4f} over {usage['total']['calls']} LLM calls")
    for task, agg in usage["by_task"].items():
        print(f"  {task:<18} {agg['calls']} calls  ${agg['cost_usd']:.4f}  {agg['latency_ms']} ms")


def read_input(value: str) -> str:
    if value == "-":
        return sys.stdin.read()
    path = Path(value)
    return path.read_text(encoding="utf-8") if path.is_file() else value


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("input", help="offer URL, path to a text file, or - for stdin")
    parser.add_argument("--profile", default=None, help="model profile (cheap, quality, local)")
    parser.add_argument("--override", action="append", default=[], help="task=provider:model (repeatable)")
    parser.add_argument("--retrieval", choices=["graph", "hybrid"], default="graph")
    decision = parser.add_mutually_exclusive_group()
    decision.add_argument("--approve", action="store_true", help="approve and save to the tracker")
    decision.add_argument("--reject", action="store_true")
    parser.add_argument("--out", type=Path, help="write the final state as JSON")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging("WARNING", as_json=False)
    text = read_input(args.input)
    overrides = dict(o.split("=", 1) for o in args.override)

    run_id = uuid.uuid4().hex[:12]
    graph = build_graph(InMemorySaver(serde=make_serde()))
    config: Any = {"configurable": {"thread_id": run_id}, "recursion_limit": settings.graph_recursion_limit}
    state_in = {
        "run_id": run_id,
        "input": text,
        "model_overrides": overrides,
        "model_profile": args.profile,
        "options": {"retrieval_mode": args.retrieval},
    }
    async with MCPToolGateway(connections_from_settings(settings)) as tools:
        ctx = GraphContext(
            tools=tools,
            max_human_revisions=settings.max_human_revisions,
            matching_batch_size=settings.matching_batch_size,
        )
        with bind_emitter(print_event, run_id), budget_scope(settings.max_cost_per_run_usd):
            out = await graph.ainvoke(state_in, config, context=ctx)
            snapshot = await graph.aget_state(config)
            if snapshot.next == ("human_approval",):
                print("\n⏸ awaiting approval")
                if args.approve or args.reject:
                    out = await graph.ainvoke(
                        Command(resume={"approved": bool(args.approve)}), config, context=ctx
                    )
    print_result(out)
    if out.get("application_id"):
        print(f"\nSaved to the tracker as {out['application_id']}")
    if args.out:
        serial = {
            k: (v.model_dump(mode="json") if hasattr(v, "model_dump") else v)
            for k, v in out.items()
            if k != "messages"
        }
        serial["usage"] = [u.model_dump(mode="json") for u in out.get("usage", [])]
        serial["evidence"] = [e.model_dump(mode="json") for e in out.get("evidence", [])]
        args.out.write_text(json.dumps(serial, indent=2, ensure_ascii=False, default=str))
    return 1 if out.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
