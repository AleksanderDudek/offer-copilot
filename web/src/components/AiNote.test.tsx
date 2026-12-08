// specs/013 AC6: the note beside every draft says a model wrote it, names the models as plain text and leaves the
// candidate as the author.
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { draftModels } from "@/lib/run";
import type { RunDetail } from "@/lib/types";
import { AiNote } from "./AiNote";

const html = (models: string[], streaming = false) =>
  renderToStaticMarkup(<AiNote models={models} streaming={streaming} />);
const totals = { calls: 1, input_tokens: 10, output_tokens: 5, cost_usd: 0.01, latency_ms: 300 };

describe("AiNote", () => {
  it("says the draft is a model's and names the models", () => {
    const out = html(["anthropic:claude-haiku-5-5", "anthropic:claude-sonnet-5-5"]);
    expect(out).toContain('role="note"');
    expect(out).toContain('aria-label="About this draft"');
    expect(out).toContain("Drafted by a model");
    expect(out).toContain("Models in this run: anthropic:claude-haiku-5-5, anthropic:claude-sonnet-5-5.");
    expect(out).toContain("check every line before you send it");
  });

  it("still says it without a list when no model is known yet", () => {
    const out = html([]);
    expect(out).toContain("Drafted by a model");
    expect(out).not.toContain("Models in this run");
  });

  it("names no models while the draft streams: the run has not called them all", () => {
    const out = html(["fake:primary"], true);
    expect(out).toContain("A model is drafting this");
    expect(out).not.toContain("fake:primary");
    expect(out).toContain("check every line before you send it");
  });

  it("renders a model id as text, never as HTML", () => {
    const out = html(['fake:<img src=x onerror="alert(1)">']);
    expect(out).not.toMatch(/<img/i);
    expect(out).toContain("fake:&lt;img src=x onerror=&quot;alert(1)&quot;&gt;");
  });
});

describe("draftModels", () => {
  it("lists the models a run called, sorted", () => {
    const usage = {
      total: totals,
      by_task: { writing: totals },
      by_model: { "openai:gpt-x": totals, "anthropic:claude-sonnet-5-5": totals },
    } as RunDetail["usage"];
    expect(draftModels({ usage })).toEqual(["anthropic:claude-sonnet-5-5", "openai:gpt-x"]);
  });

  it("is empty for a run without usage", () => {
    expect(draftModels({ usage: undefined } as unknown as RunDetail)).toEqual([]);
  });
});
