# Blueprints

Patterns from this repository that carry over to another agentic system. Each one says what problem it solves, its
shape independent of this code base, where it lives here, how to take it, the tests that hold it in place and the
pitfalls already paid for (numbered entries of `doc: docs/DECISIONS.md`). Every code, test, command and path they
name is a checked reference (DECISIONS 60, resolved by `code: tests/unit/doc_refs.py::resolve`), so a blueprint fails
a unit test when the thing it points at is renamed or removed.

| Blueprint | Use it when |
|---|---|
| [Provider-agnostic model layer](model-layer.md) | More than one LLM call, more than one model, or a cost or residency constraint that may change the model. |
| [Data access only through MCP](mcp-only-data-access.md) | Agents read data or cause side effects, and untrusted text reaches the model. |
| [The eval gate in CI](eval-gate.md) | Prompts, models or retrieval change through pull requests and quality must not drop unnoticed. |
| [The agentic SDLC kit](agentic-sdlc-kit.md) | A team builds with coding agents and wants specs, rules, reviewers and measured effect. |

The reusable code is the `dir: agentkit` package: it imports nothing from the application
(`doc: docs/adr/0005-agentkit-standalone.md`), so it can be copied or vendored as it is.
