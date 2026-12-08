"""specs/012 AC3–AC4: the cost model prices measured usage per profile, with a cache scenario and a self-hosted
comparison, falls back to the priors, and rewrites only its own part of docs/cost-model.md."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agentkit.llm.config import ModelsConfig, load_models_config
from app.config import ROOT
from scripts.cost_model import (
    BEGIN,
    END,
    Gpu,
    RunUsage,
    TaskTotals,
    break_even,
    build_report,
    latest_golden,
    main,
    price,
    render,
    self_hosted,
    usage_from_evals,
    usage_from_priors,
    write_doc,
)

CATALOG = """
providers:
  anthropic: { api_key_env: ANTHROPIC_API_KEY }
  ollama: { base_url: "http://localhost:11434" }
models:
  "anthropic:big":   { caps: [structured_output, prompt_caching], price_in: 2.0, price_out: 10.0, price_cache_read: 0.1, price_cache_write: 2.5 }
  "anthropic:small": { caps: [structured_output], price_in: 1.0, price_out: 4.0 }
  "ollama:tiny":     { caps: [structured_output], price_in: 0, price_out: 0 }
tasks:
  offer_extraction: { model: "anthropic:small" }
  writing:          { model: "anthropic:big" }
  judge:            { model: "anthropic:big" }
embeddings:
  model: "hash:64"
profiles:
  quality:
    tasks:
      offer_extraction: { model: "anthropic:big" }
  local:
    all_tasks: { model: "ollama:tiny" }
"""


@pytest.fixture
def cfg(tmp_path: Path) -> ModelsConfig:
    path = tmp_path / "models.yaml"
    path.write_text(CATALOG, encoding="utf-8")
    return load_models_config(path)


# two runs: per run 1 000 / 200 tokens of extraction and 3 000 / 1 000 of writing
USAGE = RunUsage(
    source="test",
    runs=2,
    tasks={
        "offer_extraction": TaskTotals(calls=2, input_tokens=2_000, output_tokens=400),
        "writing": TaskTotals(calls=4, input_tokens=6_000, output_tokens=2_000),
    },
)


def test_cost_per_run_is_the_exact_sum_of_tokens_times_prices(cfg: ModelsConfig) -> None:
    default = price(USAGE, cfg, None)
    # extraction on small: (1000×1 + 200×4) / 1e6; writing on big: (3000×2 + 1000×10) / 1e6
    assert default.per_run == pytest.approx(0.0018 + 0.016, abs=1e-12)
    assert {r.task: r.model for r in default.rows} == {
        "offer_extraction": "anthropic:small",
        "writing": "anthropic:big",
    }
    quality = price(USAGE, cfg, "quality")
    assert quality.per_run == pytest.approx((1000 * 2 + 200 * 10) / 1e6 + 0.016, abs=1e-12)
    assert price(USAGE, cfg, "local").per_run == 0.0


def test_a_developers_model_variables_do_not_change_the_report(
    cfg: ModelsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MODEL__WRITING", "ollama:tiny")
    assert price(USAGE, cfg, None).per_run == pytest.approx(0.0178, abs=1e-12)


def test_cache_share_prices_input_of_caching_models_at_the_cache_read_price(cfg: ModelsConfig) -> None:
    cached = price(USAGE, cfg, None, cache_share=0.5)
    # writing (big, caching): half of 3000 at 0.1, half at 2.0; extraction (small) has no caching: unchanged
    writing = (1500 * 2.0 + 1500 * 0.1 + 1000 * 10) / 1e6
    assert cached.per_run == pytest.approx(0.0018 + writing, abs=1e-12)


def test_measured_cache_tokens_are_used_as_they_are(cfg: ModelsConfig) -> None:
    measured = RunUsage(
        source="db",
        runs=1,
        tasks={
            "writing": TaskTotals(
                calls=1, input_tokens=3000, output_tokens=0, cache_read=1000, cache_write=500
            )
        },
    )
    assert price(measured, cfg, None).per_run == pytest.approx(
        (1500 * 2.0 + 1000 * 0.1 + 500 * 2.5) / 1e6, abs=1e-12
    )


def test_a_model_without_prompt_caching_bills_cached_tokens_as_input(tmp_path: Path) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(
        CATALOG.replace(
            'writing:          { model: "anthropic:big" }', 'writing: { model: "anthropic:small" }'
        )
    )
    measured = RunUsage(
        source="db",
        runs=1,
        tasks={
            "writing": TaskTotals(
                calls=1, input_tokens=3000, output_tokens=0, cache_read=1000, cache_write=500
            )
        },
    )
    # anthropic:small has no prompt_caching: all 3000 input tokens at its input price of $1 per million
    assert price(measured, load_models_config(path), None).per_run == pytest.approx(
        3000 * 1.0 / 1e6, abs=1e-12
    )


def test_the_judge_is_eval_only_and_left_out(tmp_path: Path) -> None:
    result = golden_result(tmp_path, "20261208T000000Z", profile=None)
    usage = usage_from_evals(result)
    assert "judge" not in usage.tasks
    assert usage.runs == 2
    assert usage.tasks["writing"] == TaskTotals(calls=2, input_tokens=6000, output_tokens=2000)


def test_the_latest_full_public_cloud_result_is_preferred(tmp_path: Path) -> None:
    golden_result(tmp_path, "20261201T000000Z", profile="cheap")
    golden_result(tmp_path, "20261202T000000Z", profile="local")  # newer, but a 2B model's token counts
    golden_result(tmp_path, "20261203T000000Z", profile=None, only=["one-case"])  # a subset
    golden_result(tmp_path, "20261204T000000Z", profile=None, private=True)
    path, note = latest_golden(tmp_path)
    assert path is not None and path.name.startswith("20261201") and note is None
    (tmp_path / "20261201T000000Z-golden.json").unlink()
    path, note = latest_golden(tmp_path)
    assert path is not None and path.name.startswith("20261202")
    assert note is not None and "local" in note
    for p in tmp_path.glob("*.json"):
        p.unlink()
    assert latest_golden(tmp_path) == (None, None)


def test_without_measurements_the_priors_are_used_and_named() -> None:
    usage = usage_from_priors(mode="full")
    assert usage.runs == 1 and "config/cost_model.yaml" in usage.source
    assert {"offer_extraction", "matching", "writing", "review"} <= set(usage.tasks)
    assert usage.tasks["matching"].input_tokens == round(1.4 * 7000)


GPU = Gpu(usd_per_hour=2.0, tokens_per_s=1000.0, prefill_ratio=0.1, utilisation=0.5)


def test_self_hosted_cost_gpus_and_break_even(cfg: ModelsConfig) -> None:
    sh = self_hosted(USAGE, GPU)
    # per run: 4000 input, 1200 output → (1200 + 0.1×4000) / 1000 / 0.5 = 3.2 GPU-seconds
    assert sh.gpu_seconds_per_run == pytest.approx(3.2)
    assert sh.cost_per_run == pytest.approx(3.2 / 3600 * 2.0)
    assert sh.runs_per_gpu_month == int(730 * 3600 / 3.2)
    assert sh.gpus_for(0) == 0 and sh.gpus_for(1) == 1
    assert sh.gpus_for(sh.runs_per_gpu_month + 1) == 2
    # one GPU costs $1460 a month; at $0.0178 a run the API costs more from 82 023 runs (1460 / 0.0178 = 82 022.5)
    assert break_even(0.0178, sh) == 82_023
    assert break_even(0.0, sh) is None  # a free profile never pays for a GPU
    assert break_even(sh.cost_per_run / 2, sh) is None  # cheaper than a fully used GPU: never


def test_render_names_the_source_every_profile_and_the_break_even(cfg: ModelsConfig) -> None:
    report = build_report(USAGE, cfg, cache_share=0.5, gpu=GPU, runs_per_month=1000)
    text = render(report)
    assert text.splitlines()[0].startswith("_Source: test")
    for profile in ("default", "quality", "local"):
        assert f"| {profile} |" in text
    assert "never" in text or "82 023" in text
    assert "free" in text  # the local profile
    data = json.loads(json.dumps(report.as_dict()))
    assert data["profiles"][0]["profile"] == "default"


def test_write_replaces_only_the_generated_part(tmp_path: Path) -> None:
    doc = tmp_path / "cost-model.md"
    doc.write_text(
        f"# Cost model\n\nMethod by hand.\n\n{BEGIN}\nold tables\n{END}\n\nMore by hand.\n", encoding="utf-8"
    )
    write_doc("new tables", doc)
    assert doc.read_text(encoding="utf-8") == (
        f"# Cost model\n\nMethod by hand.\n\n{BEGIN}\nnew tables\n{END}\n\nMore by hand.\n"
    )
    doc.write_text("no markers\n", encoding="utf-8")
    with pytest.raises(ValueError, match="markers"):
        write_doc("x", doc)


def test_the_committed_document_has_markers_and_the_real_config_prices() -> None:
    text = (ROOT / "docs" / "cost-model.md").read_text(encoding="utf-8")
    assert text.count(BEGIN) == 1 and text.count(END) == 1
    report = build_report(usage_from_priors(mode="full"), load_models_config(ROOT / "config" / "models.yaml"))
    assert [p.profile for p in report.profiles][:1] == ["default"]


def golden_result(
    directory: Path,
    stamp: str,
    *,
    profile: str | None,
    only: list[str] | None = None,
    private: bool = False,
    failed: bool = False,
) -> Path:
    def case(*, writing_in: int, writing_out: int) -> dict[str, Any]:
        if failed:  # a case that failed before its first model call (e.g. a revoked key) records no usage
            return {"case_id": "c", "error": "AuthenticationError", "usage": {}}
        return {
            "case_id": "c",
            "usage": {
                "by_task": {
                    "writing": {"calls": 1, "input_tokens": writing_in, "output_tokens": writing_out},
                    "judge": {"calls": 1, "input_tokens": 9_999, "output_tokens": 9_999},
                }
            },
        }

    data = {
        "kind": "golden",
        "created_at": stamp,
        "meta": {"profile": profile, "only": only, "private": private},
        "results": [case(writing_in=3000, writing_out=1000), case(writing_in=3000, writing_out=1000)],
    }
    path = directory / f"{stamp}-golden.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_a_result_without_usage_is_skipped_or_falls_back_to_the_priors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    golden_result(tmp_path, "20261201T000000Z", profile="cheap")
    failed = golden_result(
        tmp_path, "20261205T000000Z", profile="cheap", failed=True
    )  # newer, every case failed
    path, note = latest_golden(tmp_path)
    assert path is not None and path.name.startswith("20261201") and note is None

    # named explicitly, it falls back to the priors and says why, instead of pricing every profile at $0
    monkeypatch.setattr("scripts.cost_model.RESULTS_DIR", tmp_path)
    assert main(["--from-evals", str(failed), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert "no measured usage" in report["usage"]["source"]
    assert any("recorded no token usage" in n for n in report["usage"]["notes"])
    assert report["profiles"][0]["per_run"] > 0


def test_a_gpu_is_not_sized_from_nothing() -> None:
    with pytest.raises(ValueError, match="no measured runs"):
        self_hosted(RunUsage(source="x", runs=0, tasks={}), Gpu(2.5, 1500))
