# Architecture workshop (two hours)

A two-hour working session with the client's product owner, an architect, someone from security or compliance and
someone who runs production. It follows the discovery call (`doc: docs/presales/discovery-template.md`) and ends with
a pilot scope everyone in the room has agreed. The demo (`doc: docs/presales/demo-script.md`) runs inside it.

**Before the session:** the discovery brief is sent to the attendees; the stack runs on the presenter's machine
(`cmd: docker compose up -d`, then `cmd: uv run python scripts/ingest.py --profile-dir data/profile.example` and
`cmd: uv run python scripts/build_graph.py`); the open questions are on the first slide.

## Agenda

| Minutes | Item | Goal | Material |
|---|---|---|---|
| 10 | Goals and the decision at the end of the process | One sentence everyone signs: which decision the system prepares, and who makes it. | the discovery brief |
| 15 | Demo | See one document go through the agents to a human decision, with its evidence, cost and trace. | `doc: docs/presales/demo-script.md` |
| 20 | Architecture walkthrough | Agents in a graph, data only through MCP tools, the model router per task, the human approval step. | `doc: README.md#architecture`, `doc: docs/mcp-standards.md` |
| 15 | Data and integrations | Map the client's sources and target systems to MCP servers; mark the legacy ones. | the discovery answers, `doc: docs/adr/0016-legacy-ats-adapter.md` |
| 10 | Break | | |
| 15 | Quality: evals and guardrails | Agree the golden set, the metrics and the gate's thresholds; walk through prompt-injection defences. | `doc: docs/security/owasp-llm.md`, `cmd: uv run python evals/gate.py` |
| 15 | Cost and models | Pick a profile per task, see the cost per run and per month, decide on self-hosting. | `doc: docs/cost-model.md`, `route: POST /runs/estimate` |
| 10 | Residency, security and deployment | Where it runs (the client's Azure tenant or Kubernetes), secrets, retention, AI Act position. | `doc: docs/azure.md`, `doc: docs/deploy.md`, `doc: docs/governance/ai-act-assessment.md` |
| 10 | Way of working | How the team builds it with agents, and how the effect is measured. | `doc: docs/agentic-sdlc.md`, `doc: docs/reports/sdlc-metrics.md` |

## Outputs

- **Pilot scope:** one process, one source of knowledge, one target system, the golden set's size and owner.
- **Decisions:** model profile per task, deployment target, residency rule, retention periods. Each one either
  confirms a default of this repository or becomes an ADR in the pilot.
- **Success metrics:** the eval thresholds and the business baseline to beat, with who measures them and when.
- **Open risks:** added to the risk register (`doc: docs/governance/risk-register.md`), each with an owner.

## Facilitation notes

- Keep the architecture discussion on the diagram; implementation details go to a parking list.
- When a question has no owner in the room, write it down with a name and a date rather than guessing.
- If the demo cannot reach a model provider, run it on the local profile (the fallbacks in the demo script).
