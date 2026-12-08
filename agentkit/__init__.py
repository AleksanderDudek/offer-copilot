"""agentkit: reusable building blocks for agentic systems (reference implementation / accelerator).

* ``agentkit.llm``      - provider-agnostic model router (tasks -> provider:model), structured output,
                          fallbacks, usage and cost accounting, Pydantic AI model factory
* ``agentkit.mcp``      - MCP tool gateway (long-lived sessions, reconnects, events)
* ``agentkit.tracing``  - run events, structured logging, tracing (Langfuse / OpenTelemetry)
* ``agentkit.context``  - context engineering: token budgets, evidence selection, untrusted-data isolation
* ``agentkit.evals``    - evaluation metrics and the regression gate
* ``agentkit.prompts``  - versioned prompt library

It never imports the host application; configure it through the environment or
``agentkit.settings.set_settings_provider``.
"""
