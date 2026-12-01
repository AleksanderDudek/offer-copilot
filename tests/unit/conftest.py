from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from app.llm.config import ModelsConfig, load_models_config, set_models_config
from app.llm.fake import FakeChatModel, clear_fakes, register_fake

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


@pytest.fixture
def fake_config(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModelsConfig]:
    """Process-wide model config pointing every task at fake models; restored after the test."""
    for key in list(__import__("os").environ):
        if key.startswith("MODEL__") or key == "MODEL_PROFILE":
            monkeypatch.delenv(key, raising=False)
    cfg = load_models_config(FIXTURES / "models.test.yaml")
    set_models_config(cfg)
    yield cfg
    set_models_config(None)
    clear_fakes()


@pytest.fixture
def fakes(fake_config: ModelsConfig) -> dict[str, FakeChatModel]:
    return {
        "primary": register_fake("primary", FakeChatModel()),
        "backup": register_fake("backup", FakeChatModel()),
        "json-only": register_fake("json-only", FakeChatModel()),
    }
