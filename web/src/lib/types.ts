// Response shapes of the endpoints that answer a plain JSON object (their OpenAPI schema is
// `additionalProperties: true`, so `pnpm gen:api` gives only request types for them). They mirror
// app/services/runs.py (`get`, `list`), app/models/schemas.py, app/api/routes/system.py and the GraphQL types in
// app/graphql/types.py. tests/integration/test_ui_contract.py reads these interfaces and checks that the API sends
// every field declared without `?`: change both sides together.

export type RunStatus =
  | "running"
  | "awaiting_triage"
  | "awaiting_approval"
  | "done"
  | "rejected"
  | "stopped"
  | "error";
export type Mode = "full" | "quick";
export type MatchStatus = "direct" | "transferable" | "missing";
export type ApplicationStatus = "draft" | "sent" | "interview" | "rejected" | "offer";
export const APPLICATION_STATUSES: readonly ApplicationStatus[] = ["draft", "sent", "interview", "rejected", "offer"];

export interface Salary {
  min: number | null;
  max: number | null;
  currency: string | null;
  period: "hour" | "day" | "month" | "year" | null;
  contract: string | null;
}

export interface Requirement {
  name: string;
  level: string;
  canonical: string | null;
}

export interface Offer {
  title: string;
  company: string | null;
  location: string | null;
  work_mode: string;
  seniority: string | null;
  contract_types: string[];
  salaries: Salary[];
  language: "pl" | "en";
  required_skills: Requirement[];
  nice_to_have: Requirement[];
  responsibilities: string[];
  source_url: string | null;
}

export interface GraphPath {
  nodes: string[];
  relations: string[];
  evidence_chunk_ids: string[];
}

export interface Evidence {
  chunk_id: string;
  doc_id: string | null;
  doc_title: string | null;
  heading: string | null;
  text: string;
  score: number;
}

export interface RequirementMatch {
  requirement: string;
  canonical: string | null;
  level: string;
  nice_to_have: boolean;
  status: MatchStatus;
  score: number;
  rationale: string;
  evidence_chunk_ids: string[];
  graph_path: GraphPath | null;
}

export interface MatchReport {
  overall_score: number;
  summary: string;
  requirements: RequirementMatch[];
  strengths: string[];
  gaps: string[];
  retrieval_mode: "graph" | "hybrid";
  counts: Record<MatchStatus, number>;
}

export interface Draft {
  cv_markdown: string;
  recruiter_message: string;
  language: "pl" | "en";
  revision: number;
  message_words: number;
}

export interface ReviewIssue {
  severity: "blocker" | "major" | "minor";
  category: string;
  message: string;
  quote: string | null;
}

export interface Review {
  passed: boolean;
  issues: ReviewIssue[];
  grounding_score: number | null;
  coverage: number | null;
  round: number;
}

export interface UsageTotals {
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  latency_ms: number;
}

/** The pause payload (`interrupt(...)`) of a run waiting for the user. */
export interface Awaiting {
  type: "triage" | "approval";
  /** approval: requests for changes still allowed */
  revisions_left?: number;
  /** triage: the match in short */
  match?: { overall_score: number; summary?: string; missing_required?: string[] } | null;
}

export interface RunDetail {
  run_id: string;
  status: RunStatus;
  error: string | null;
  created_at: string;
  updated_at: string;
  input: string;
  file_ref: string | null;
  mode: Mode;
  model_profile: string | null;
  trace_url: string | null;
  next: string[];
  awaiting: Awaiting | null;
  offer: Offer | null;
  match: MatchReport | null;
  evidence: Evidence[];
  draft: Draft | null;
  review: Review | null;
  review_rounds: number;
  human_revisions: number;
  application_id: string | null;
  usage: { total: UsageTotals; by_task: Record<string, UsageTotals>; by_model: Record<string, UsageTotals> };
}

export interface RunSummary {
  run_id: string;
  status: RunStatus;
  mode: Mode;
  title: string | null;
  company: string | null;
  match_score: number | null;
  cost_usd: number | null;
  error: string | null;
  created_at: string;
  input: string;
  file_ref: string | null;
}

export interface Application {
  id: string;
  run_id: string | null;
  title: string;
  company: string | null;
  offer_url: string | null;
  match_score: number | null;
  cv_markdown: string;
  recruiter_message: string;
  notes: string;
  status: ApplicationStatus;
  status_history: { status?: string; note?: string; at?: string }[];
  created_at: string;
  updated_at: string;
}

export interface ConfigIssue {
  level: "error" | "warning";
  message: string;
  task: string | null;
  model: string | null;
  profile: string | null;
}

export interface Health {
  status: "ok" | "degraded";
  database: { ok: boolean; error?: string };
  mcp: Record<string, { ok: boolean; error?: string }>;
  models: { profile: string; valid: boolean; issues: ConfigIssue[] };
  knowledge_base: {
    ok?: boolean;
    error?: string;
    entities?: number | null;
    chunks?: number;
    reindex_needed?: boolean;
    warning?: string | null;
  };
}

export interface ModelsView {
  profile: string;
  profiles: string[];
  error?: string;
  tasks: Record<string, { model: string; fallbacks: string[] }>;
}

export interface Estimate {
  mode: Mode;
  model_profile: string;
  cost_usd: { low: number; expected: number; high: number };
  duration_s: number;
  based_on_runs: number;
  over_budget: boolean;
  notes: string[];
  tasks: { task: string; model: string; calls: number; cost_usd: number; duration_s: number; source: string }[];
}

export interface RebuildProgress {
  status: "idle" | "running" | "done" | "error";
  stage?: string | null;
  error?: string;
  pending?: boolean;
}

export interface ProfileDocument {
  id: string;
  path: string;
  title: string | null;
  doc_type: string | null;
  updated_at: string;
  chunks: number;
}

export interface ProfileDocuments {
  demo: boolean;
  folder: string;
  documents: ProfileDocument[];
  rebuild: RebuildProgress;
}

export interface Upload {
  file_ref: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  deduplicated: boolean;
}

export interface MetricsSummary {
  window_days: number;
  runs: { total: number; by_status: Record<string, number>; cost_total_usd: number | null };
  values: Record<string, number | null>;
  slo: { metric: string; op: string; target: number; description: string; value: number | null; met: boolean | null }[];
  alerts: { name: string; metric: string; severity: "info" | "warning" | "critical"; message: string; value: number | null }[];
  llm: {
    task: string;
    model: string;
    calls: number;
    cost_usd: number | null;
    latency_p50_ms: number | null;
    latency_p95_ms: number | null;
    fallback_rate: number | null;
    discarded: number;
  }[];
  nodes: { node: string; runs: number; latency_p95_ms: number | null; budget_ms: number | null; over_budget: boolean }[];
  evals: { kind: string; file: string; created_at: string | null; aggregate: Record<string, unknown> | null }[];
}
