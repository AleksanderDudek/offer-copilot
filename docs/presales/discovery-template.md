# Discovery template

Questions for the first conversation with a client who wants an agentic system like this one: agents that read
untrusted documents, match them against the client's own knowledge, draft an output and leave the decision to a
person. Each question says why its answer changes the design, so the conversation ends with decisions, not notes.
Use it before the architecture workshop (`doc: docs/presales/workshop-agenda.md`); the demo
(`doc: docs/presales/demo-script.md`) shows the answers working.

How to use it: one owner per area on the client's side, answers written into the "Answer" column during the call,
open points listed at the end of each section. Fifty minutes cover it when the right people are in the room.

## Process

| Question | Why it matters for the design | Answer |
|---|---|---|
| Which decision does the process end in, and who makes it today? | The graph ends in a human decision (`human_approval`); the decision maker and their tool decide what the approval step shows and where its result goes. | |
| How many documents a day, and how fast must an answer come? | Sets the run mode (a quick check or a full run), the parallelism of matching, and whether streaming matters (docs/spec.md §5). | |
| Which steps must a person see and be able to change before anything is saved? | Writer and reviewer never write; the approval step can edit, reject or send back. More checkpoints mean more interrupts in the graph. | |
| What happens today when the input is not what was expected (wrong document, two in one)? | The supervisor classifies the input first and asks a model only when it is ambiguous; the rejection path needs a message and an audit entry. | |
| Who reviews the output's quality, and how often? | Feeds the golden set and the review cadence of the eval gate (`doc: docs/agentic-sdlc.md`). | |

## Data

| Question | Why it matters for the design | Answer |
|---|---|---|
| Where does the knowledge the agents match against live (files, a database, a wiki), and who owns it? | Decides the ingest (parsers, chunking) and which MCP server exposes it; the agents never read a source directly. | |
| Which formats arrive (PDF, scans, Word, HTML)? Are there scans without a text layer? | Picks the parser chain: Docling locally, Document Intelligence on Azure, OCR or not (`doc: docs/azure.md`). | |
| How often does that knowledge change, and must an answer cite the version it used? | Every fact in a result cites a `chunk_id`; a fast-changing source needs re-indexing on change, not nightly. | |
| Is there personal data in the inputs or the knowledge? Whose? | Pseudonymisation before a provider outside the tenant, retention per data kind (`doc: docs/governance/data-retention.md`). | |
| Can we have 15–30 real, anonymised examples with the expected outcome? | They become the golden set and the eval gate's baseline; without them quality is an opinion. | |
| Are the inputs untrusted (from outside the company)? | Untrusted text goes to the models inside an isolation block and through the injection guardrail; a trusted-only flow can relax neither. | |

## Integrations

| Question | Why it matters for the design | Answer |
|---|---|---|
| Where must the result end up (an ATS, a CRM, a ticket system, e-mail)? | Each target is one MCP server with write tools behind the human decision; a legacy one gets an anti-corruption layer (ADR 0016). | |
| How is that system reached: REST, SOAP, files on SFTP, a database? Is there a test instance? | Sets the adapter, its retries and circuit breaker, and whether contract tests can run in CI. | |
| How do users sign in, and which roles exist? | API keys today; SSO and roles change the auth layer, a path that always needs a human review (`doc: docs/ai-engineering-standards.md`). | |
| Which observability stack is in place (OpenTelemetry, Langfuse, Application Insights)? | The tracing interface exports to OTLP or Langfuse; costs per run are in Postgres either way. | |
| Who runs it: the client's platform team, us, a managed service? | Picks between Docker Compose, the Helm chart on Kubernetes, and Terraform for the cloud (`doc: docs/deploy.md`). | |

## Legal limits

| Question | Why it matters for the design | Answer |
|---|---|---|
| Must the data stay in a region or a country (data residency)? | Picks the model providers and regions per task; a residency rule can rule out a provider entirely. | |
| Must everything run in the client's own Azure tenant? | The Azure option keeps models (Foundry), files (Blob Storage), parsing (Document Intelligence) and search (AI Search) in the tenant, with Entra ID sign-in and no keys (ADR 0019, `doc: docs/azure.md`). | |
| Does the use case fall under the AI Act's high-risk list (for example decisions about employment or credit)? | A high-risk use needs a risk management system, logging and human oversight by design; this project's own scope was limited for that reason (ADR 0017). | |
| May inputs and outputs be sent to a provider that keeps them for abuse monitoring? | Zero-retention agreements or a local model (`local` profile) for some tasks. | |
| How long may inputs, outputs and logs be kept, and who may erase them? | Retention jobs per table, erasure on request, and what the audit log keeps (`doc: docs/governance/data-retention.md`). | |
| Is there a works council, a DPO or a security review that must sign off? | Adds the model card and the risk register to the deliverables (`doc: docs/governance/model-card.md`). | |

## Success metrics

| Question | Why it matters for the design | Answer |
|---|---|---|
| What does a good outcome look like, in numbers, for one document? | Becomes the eval metrics and the gate's thresholds (extraction F1, match accuracy, grounding). | |
| What is the baseline today: time per document, error rate, cost? | Without a baseline the pilot cannot show an effect; we measure the same things before and after. | |
| Which error is worse: a wrong match accepted, or a right one missed? | Tunes the matcher's thresholds and what the reviewer blocks. | |
| How will adoption be measured (documents processed, decisions overturned)? | The approval step records every decision in the audit log; overturned drafts become new eval cases. | |
| How should the delivery itself be measured (lead time, review findings, cost per week)? | The SDLC metrics report answers it from the repository (`doc: docs/reports/sdlc-metrics.md`). | |

## Token budget

| Question | Why it matters for the design | Answer |
|---|---|---|
| What may one document cost at most, and what may a month cost? | Picks a model per task (the profiles `cheap`, `quality`, `fast`, `local`, `azure`) and a budget per run; the cost model turns usage into a monthly figure (`doc: docs/cost-model.md`). | |
| Are there committed-use discounts or a preferred provider? | Moves tasks to that provider in `config/models.yaml` without code changes. | |
| Is self-hosting a model an option (GPU budget, operations)? | The cost model's break-even shows the volume above which a GPU pays for itself. | |
| Who approves a change of model, and on what evidence? | A model change runs the model matrix and the eval gate before it ships (`doc: docs/ai-engineering-standards.md`). | |
| How long may a run take before it is stopped? | Timeouts per task and the context budget per prompt cap both latency and tokens. | |

## After the call

- Answers go into a short brief: the decisions taken, the open questions with an owner and a date.
- The workshop agenda is adjusted to the open questions (`doc: docs/presales/workshop-agenda.md`).
- The golden-set examples are requested in writing, with the anonymisation rules agreed.
