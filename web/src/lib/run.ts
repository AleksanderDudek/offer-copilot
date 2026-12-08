// What the run page shows, folded from the event stream. Pure: (view, event) -> new view.

import type { RunDetail } from "./types";

export const STEPS = [
  { key: "supervisor", label: "Intake", sub: "URL or text? Is it an offer?", quickOnly: false },
  { key: "offer_analyst", label: "Offer analysis", sub: "fetch · parse · extract requirements", quickOnly: false },
  { key: "profile_matcher", label: "Profile match", sub: "GraphRAG per requirement", quickOnly: false },
  { key: "triage", label: "Quick check", sub: "write the application or skip", quickOnly: true },
  { key: "writer", label: "Writer", sub: "tailored CV and message", quickOnly: false },
  { key: "reviewer", label: "Reviewer", sub: "grounding · coverage · length", quickOnly: false },
  { key: "human_approval", label: "Your approval", sub: "approve, edit or ask for changes", quickOnly: false },
] as const;

export type StepState = "pending" | "running" | "done" | "error" | "waiting";

export interface Step {
  state: StepState;
  /** how many times the node ran (the writer runs again for each revision) */
  runs: number;
  ms: number;
  cost: number;
  error: string | null;
}

export type LogKind = "tool" | "llm" | "fallback" | "guardrail" | "error";
export interface LogLine {
  kind: LogKind;
  text: string;
}

export interface RunView {
  /** last stored event seq: resume the stream after it */
  seq: number;
  steps: Partial<Record<string, Step>>;
  cost: number;
  calls: number;
  guardrails: number;
  log: LogLine[];
  /** the draft while the writer writes (draft_delta): `key` is `revision:attempt` */
  live: { key: string | null; text: string };
  /** the last resting event (awaiting_triage / awaiting_approval / done / error), null while it runs */
  rest: string | null;
}

export const LOG_LIMIT = 400;

export function initialView(): RunView {
  return { seq: 0, steps: {}, cost: 0, calls: 0, guardrails: 0, log: [], live: { key: null, text: "" }, rest: null };
}

const EMPTY: Step = { state: "pending", runs: 0, ms: 0, cost: 0, error: null };

const num = (x: unknown): number => (typeof x === "number" && Number.isFinite(x) ? x : 0);
const str = (x: unknown): string => (typeof x === "string" ? x : x == null ? "" : String(x));
export const money = (x: number): string => `$${x.toFixed(4)}`;

function withStep(view: RunView, node: string, change: (s: Step) => Step): RunView {
  return { ...view, steps: { ...view.steps, [node]: change(view.steps[node] ?? EMPTY) } };
}

function addLog(view: RunView, kind: LogKind, text: string): RunView {
  const log = view.log.length >= LOG_LIMIT ? view.log.slice(-LOG_LIMIT + 1) : view.log;
  return { ...view, log: [...log, { kind, text }] };
}

export function reduce(prev: RunView, type: string, d: Record<string, unknown>): RunView {
  let view: RunView = typeof d.seq === "number" ? { ...prev, seq: Math.max(prev.seq, d.seq) } : prev;
  const node = str(d.node);
  switch (type) {
    case "node_started": {
      if (node === "writer") view = { ...view, live: { key: null, text: "" } }; // a retried writer starts afresh
      // the approval node restarts when resumed (LangGraph interrupt semantics): that is not a second round
      return withStep({ ...view, rest: null }, node, (s) => ({
        ...s,
        state: "running",
        error: null,
        runs: node === "human_approval" && s.runs > 0 ? s.runs : s.runs + 1,
      }));
    }
    case "node_finished": {
      const error = d.error ? str(d.error) : null;
      return withStep(view, node, (s) => ({
        ...s,
        state: error ? "error" : "done",
        ms: s.ms + num(d.ms),
        cost: s.cost + num(d.cost_usd),
        error,
      }));
    }
    case "tool_called": {
      const ok = d.ok !== false;
      const args = JSON.stringify(d.args ?? {}).slice(0, 80);
      const text = `${ok ? "·" : "✗"} ${str(d.server)}.${str(d.tool)}(${args}) ${num(d.ms)} ms${ok ? "" : ` — ${str(d.error)}`}`;
      return addLog(view, ok ? "tool" : "error", text);
    }
    case "llm_called": {
      const cost = num(d.cost_usd);
      const fb = num(d.fallback_index) ? " (fallback)" : "";
      const text =
        `◆ ${str(d.task)} → ${str(d.provider)}:${str(d.model)}${fb} · ` +
        `${num(d.input_tokens)}→${num(d.output_tokens)} tok · ${money(cost)} · ${(num(d.latency_ms) / 1000).toFixed(1)} s`;
      return addLog({ ...view, cost: view.cost + cost, calls: view.calls + 1 }, "llm", text);
    }
    case "llm_fallback":
      return addLog(view, "fallback", `! ${str(d.model)} failed, trying the fallback (${str(d.error).slice(0, 90)})`);
    case "guardrail_triggered": {
      const text = `⚑ ${str(d.kind)} ${str(d.action)} in ${node}: ${str(d.detail)}`;
      return addLog({ ...view, guardrails: view.guardrails + 1 }, "guardrail", text);
    }
    case "draft_delta": {
      const key = `${num(d.revision)}:${num(d.attempt)}`;
      const text = view.live.key === key ? view.live.text + str(d.text) : str(d.text);
      return { ...view, live: { key, text } };
    }
    case "awaiting_triage":
      return withStep({ ...view, rest: type }, "triage", (s) => ({ ...s, state: "waiting" }));
    case "awaiting_approval":
      return withStep({ ...view, rest: type }, "human_approval", (s) => ({ ...s, state: "waiting" }));
    case "done":
      return { ...view, rest: type };
    case "error":
      return addLog({ ...view, rest: type }, "error", `✗ ${str(d.message)}`);
    default:
      return view;
  }
}

/** CV and message out of the writer's streamed text (`<cv>…</cv><message>…</message>`, possibly unfinished). */
export function splitDraft(text: string): { cv: string; message: string } {
  const opened = text.match(/<cv>\s*/i);
  const cv = opened ? (text.slice((opened.index ?? 0) + opened[0].length).split(/<\/cv>|<message>/i)[0] ?? "") : "";
  const message = text.match(/<message>\s*([\s\S]*?)(?:<\/message>|$)/i)?.[1] ?? "";
  return { cv, message };
}

/** Words as the API counts them (app/models/schemas.py `count_words`): tokens with a letter or digit. */
export function countWords(text: string): number {
  return text.split(/\s+/).filter((t) => /[\p{L}\p{N}]/u.test(t)).length;
}

export const MESSAGE_WORD_LIMIT = 120;

/** The models a run has called so far (`provider:model`, sorted), for the note that says who wrote the draft. */
export function draftModels(run: Pick<RunDetail, "usage">): string[] {
  return Object.keys(run.usage?.by_model ?? {}).sort();
}
