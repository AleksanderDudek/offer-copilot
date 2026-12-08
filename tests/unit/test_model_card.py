"""specs/013 AC3: the model card's table is what the committed configuration resolves to, says when each task runs
(and the code agrees), marks the providers trusted with personal data, and --write / --check behave."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agentkit.llm.config import TaskConfig
from app.config import ROOT
from app.guardrails.config import PiiConfig
from scripts import model_card
from scripts.cost_model import replace_generated
from tests.unit.test_governance_docs import MODEL_CARD, sections

WHERE = {"run": ("app/graph", "app/guardrails"), "indexing": ("kg",), "evals": ("evals",)}
HAND_WRITTEN = [
    "Purpose",
    "Intended users and uses",
    "Out-of-scope uses",
    "Models",
    "Data the models see",
    "Evaluation results",
    "Known limitations",
]


def sources(*dirs: str) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for d in dirs for p in (ROOT / d).rglob("*.py"))


def test_the_committed_table_is_what_the_config_resolves_to() -> None:
    text = MODEL_CARD.read_text(encoding="utf-8")
    assert (
        replace_generated(text, model_card.table(*model_card.load()), model_card.BEGIN, model_card.END)
        == text
    )


def test_the_hand_written_sections_are_there_and_results_are_cited() -> None:
    found = sections(MODEL_CARD.read_text(encoding="utf-8"), "##")
    assert list(found) == HAND_WRITTEN
    assert all(body.strip() for body in found.values())
    assert len(re.findall(r"`result: [^`]+`", found["Evaluation results"])) >= 3


def test_the_developers_environment_never_reaches_the_table(monkeypatch: pytest.MonkeyPatch) -> None:
    before = model_card.table(*model_card.load())
    monkeypatch.setenv("MODEL__WRITING", "openai:gpt-x")
    monkeypatch.setenv("MODEL_PROFILE", "quality")
    assert model_card.table(*model_card.load()) == before


@pytest.mark.parametrize("task", sorted(model_card.WHEN))
def test_each_task_runs_where_the_card_says(task: str) -> None:
    kind, _ = model_card.WHEN[task]
    assert f'"{task}"' in sources(*WHERE[kind]), f"{task} is not called in {WHERE[kind]}"


def test_every_configured_task_has_a_row() -> None:
    models, pii = model_card.load()
    rows = [line for line in model_card.table(models, pii).splitlines() if line.startswith("| `")]
    assert [r.split("`")[1] for r in rows] == list(models.tasks)
    assert set(models.tasks) == set(model_card.WHEN)


def test_a_task_without_a_when_is_refused() -> None:
    models, pii = model_card.load()
    extra = models.model_copy(
        update={"tasks": {**models.tasks, "new_task": TaskConfig(model="anthropic:claude-haiku-5-5")}}
    )
    with pytest.raises(KeyError, match="new_task"):
        model_card.table(extra, pii)


def test_the_trusted_mark_follows_skip_providers() -> None:
    models, pii = model_card.load()
    shipped = model_card.table(models, pii)
    assert "`ollama:qwen3.5:2b`†" in shipped and "`anthropic:claude-haiku-5-5`†" not in shipped
    flipped = model_card.table(models, PiiConfig(skip_providers=["anthropic"]))
    assert "`anthropic:claude-haiku-5-5`†" in flipped and "`ollama:qwen3.5:2b`†" not in flipped
    off = model_card.table(models, PiiConfig(enabled=False))
    assert "pseudonymisation is turned off" in off


def test_no_fallback_repeats_the_model_it_backs_up() -> None:
    """A fallback equal to its model retries the same thing: the generated table showed one (quality/review)."""
    models, _ = model_card.load()
    for profile in [None, *models.profiles]:
        for task, cfg in models.effective_tasks(profile, env={}).items():
            assert cfg.model not in cfg.fallbacks, (
                f"{profile or 'default'}/{task}: {cfg.model} falls back to itself"
            )
            assert len(set(cfg.fallbacks)) == len(cfg.fallbacks), (
                f"{profile or 'default'}/{task}: repeated fallback"
            )


def test_write_keeps_the_hand_written_part_and_check_finds_drift(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    doc = tmp_path / "card.md"
    doc.write_text(
        f"# Mine\n\nBefore.\n{model_card.BEGIN}\nstale\n{model_card.END}\nAfter.\n", encoding="utf-8"
    )
    assert model_card.main(["--check", "--doc", str(doc)]) == 1
    assert "out of date" in capsys.readouterr().err
    assert model_card.main(["--write", "--doc", str(doc)]) == 0
    text = doc.read_text(encoding="utf-8")
    assert text.startswith("# Mine\n\nBefore.\n") and text.endswith(f"{model_card.END}\nAfter.\n")
    assert "stale" not in text and "| `writing` |" in text
    assert model_card.main(["--check", "--doc", str(doc)]) == 0
