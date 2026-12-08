"""Provider-agnostic model layer. Import from here, never construct model clients elsewhere."""

from agentkit.llm.config import ConfigError, get_models_config, set_models_config
from agentkit.llm.registry import (
    MissingCredentialsError,
    UnsupportedProviderError,
    context_budget,
    get_model,
    get_pydantic_ai_model,
    get_runnable,
)
from agentkit.llm.structured import (
    AllModelsFailedError,
    CallResult,
    StructuredOutputError,
    get_structured,
    get_text,
    get_tool_caller,
)
from agentkit.llm.usage import BudgetExceededError, budget_scope, summarize_usage

__all__ = [
    "AllModelsFailedError",
    "BudgetExceededError",
    "CallResult",
    "ConfigError",
    "MissingCredentialsError",
    "StructuredOutputError",
    "UnsupportedProviderError",
    "budget_scope",
    "context_budget",
    "get_model",
    "get_models_config",
    "get_pydantic_ai_model",
    "get_runnable",
    "get_structured",
    "get_text",
    "get_tool_caller",
    "set_models_config",
    "summarize_usage",
]
