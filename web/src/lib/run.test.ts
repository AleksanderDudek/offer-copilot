import { describe, expect, it } from "vitest";
import { countWords, initialView, LOG_LIMIT, reduce, splitDraft, type RunView } from "./run";

const fold = (events: [string, Record<string, unknown>][], from: RunView = initialView()) =>
  events.reduce((view, [type, data]) => reduce(view, type, data), from);

describe("reduce", () => {
  it("tracks steps, time, cost and the last seq", () => {
    const view = fold([
      ["node_started", { seq: 1, node: "supervisor" }],
      ["llm_called", { seq: 2, node: "supervisor", task: "supervisor", cost_usd: 0.01, provider: "fake", model: "m" }],
      ["node_finished", { seq: 3, node: "supervisor", ms: 1200, cost_usd: 0.01 }],
      ["node_started", { seq: 4, node: "offer_analyst" }],
    ]);
    expect(view.seq).toBe(4);
    expect(view.steps.supervisor).toMatchObject({ state: "done", runs: 1, ms: 1200, cost: 0.01 });
    expect(view.steps.offer_analyst?.state).toBe("running");
    expect(view.cost).toBeCloseTo(0.01);
    expect(view.calls).toBe(1);
    expect(view.log.at(-1)?.kind).toBe("llm");
  });

  it("marks a failed node and the resting events", () => {
    const view = fold([
      ["node_started", { seq: 1, node: "writer" }],
      ["node_finished", { seq: 2, node: "writer", ms: 10, error: "model timed out" }],
      ["error", { seq: 3, message: "model timed out", recoverable: true }],
    ]);
    expect(view.steps.writer).toMatchObject({ state: "error", error: "model timed out" });
    expect(view.rest).toBe("error");
  });

  it("counts writer rounds but not the approval node restarting on resume", () => {
    const view = fold([
      ["node_started", { seq: 1, node: "writer" }],
      ["node_started", { seq: 2, node: "human_approval" }],
      ["awaiting_approval", { seq: 3 }],
      ["node_started", { seq: 4, node: "human_approval" }],
      ["node_started", { seq: 5, node: "writer" }],
    ]);
    expect(view.steps.writer?.runs).toBe(2);
    expect(view.steps.human_approval?.runs).toBe(1);
    expect(view.rest).toBeNull(); // running again after the decision
  });

  it("waits at triage and at approval", () => {
    expect(fold([["awaiting_triage", { seq: 1 }]]).steps.triage?.state).toBe("waiting");
    expect(fold([["awaiting_approval", { seq: 1 }]]).steps.human_approval?.state).toBe("waiting");
  });

  it("builds the live draft per revision and attempt and resets it when the writer starts again", () => {
    let view = fold([
      ["draft_delta", { revision: 0, attempt: 0, text: "<cv>Hello" }],
      ["draft_delta", { revision: 0, attempt: 0, text: " world" }],
    ]);
    expect(view.live).toEqual({ key: "0:0", text: "<cv>Hello world" });
    expect(view.seq).toBe(0); // live-only events carry no seq
    view = reduce(view, "draft_delta", { revision: 0, attempt: 1, text: "<cv>Again" });
    expect(view.live.text).toBe("<cv>Again");
    view = reduce(view, "node_started", { seq: 9, node: "writer" });
    expect(view.live).toEqual({ key: null, text: "" });
  });

  it("counts guardrail events and keeps the log bounded", () => {
    let view = reduce(initialView(), "guardrail_triggered", {
      kind: "injection",
      action: "neutralized",
      node: "offer_analyst",
      detail: "2 rules",
    });
    expect(view.guardrails).toBe(1);
    expect(view.log[0]).toEqual({ kind: "guardrail", text: "⚑ injection neutralized in offer_analyst: 2 rules" });
    for (let i = 0; i < LOG_LIMIT + 50; i++) view = reduce(view, "tool_called", { server: "s", tool: "t", ok: true });
    expect(view.log).toHaveLength(LOG_LIMIT);
  });

  it("ignores unknown events and does not mutate the previous view", () => {
    const before = initialView();
    const after = reduce(before, "node_started", { seq: 1, node: "supervisor" });
    expect(before.steps).toEqual({});
    expect(reduce(after, "something_new", { seq: 2 })).toMatchObject({ seq: 2 });
  });
});

describe("splitDraft", () => {
  it("splits a finished draft", () => {
    expect(splitDraft("<cv>\n# Jan\n</cv>\n<message>Hi there</message>")).toEqual({
      cv: "# Jan\n",
      message: "Hi there",
    });
  });
  it("handles an unfinished stream", () => {
    expect(splitDraft("<cv># Ja")).toEqual({ cv: "# Ja", message: "" });
    expect(splitDraft("<cv>x</cv><message>Hel")).toEqual({ cv: "x", message: "Hel" });
    expect(splitDraft("thinking")).toEqual({ cv: "", message: "" });
  });
});

describe("countWords", () => {
  it("counts like the API", () => {
    expect(countWords("AI/ML — and 3 more")).toBe(4);
    expect(countWords("  ")).toBe(0);
    expect(countWords("Zażółć gęślą jaźń")).toBe(3);
  });
});
