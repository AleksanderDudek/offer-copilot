"use client";

// AC2: an offer as a URL, pasted text or a file; quick check or full application; model profile and, under
// "Advanced", per-task models. Start opens the run page.
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/lib/api";
import { errorText } from "@/lib/format";
import { useLoad } from "@/lib/hooks";
import type { Mode } from "@/lib/types";
import { EstimateBox } from "./EstimateBox";

const ACCEPT = ".pdf,.docx,.md,.txt,.html,.htm";

export function NewRunForm() {
  const router = useRouter();
  const [source, setSource] = useState<"text" | "file">("text");
  const [input, setInput] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [mode, setMode] = useState<Mode>("full");
  const [profile, setProfile] = useState("");
  const [retrieval, setRetrieval] = useState<"graph" | "hybrid">("graph");
  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const models = useLoad(`models:${profile}`, () => api.models(profile || undefined));

  const chosen = Object.fromEntries(Object.entries(overrides).filter(([, v]) => v.trim()));
  const ready = source === "text" ? input.trim().length > 0 : file !== null;

  async function start(e: React.FormEvent) {
    e.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    try {
      const fileRef = source === "file" && file ? (await api.uploadOffer(file)).file_ref : null;
      const { run_id } = await api.startRun({
        ...(fileRef ? { file_ref: fileRef } : { input: input.trim() }),
        mode,
        model_profile: profile || null,
        model_overrides: chosen,
        options: { retrieval_mode: retrieval },
      });
      router.push(`/run/?id=${encodeURIComponent(run_id)}`);
    } catch (err) {
      setError(errorText(err));
      setBusy(false);
    }
  }

  return (
    <div className="grid-2">
      <form className="card stack" onSubmit={start} aria-labelledby="new-run-title">
        <div className="card-head">
          <h2 id="new-run-title">A new offer</h2>
          <span className="hint">⌘/Ctrl + Enter starts</span>
        </div>

        <fieldset>
          <legend>The offer</legend>
          <div className="row" role="radiogroup" aria-label="Offer source">
            <label className="row" style={{ fontWeight: 400 }}>
              <input type="radio" name="source" checked={source === "text"} onChange={() => setSource("text")} /> URL or
              text
            </label>
            <label className="row" style={{ fontWeight: 400 }}>
              <input type="radio" name="source" checked={source === "file"} onChange={() => setSource("file")} /> A
              file
            </label>
          </div>
          {source === "text" ? (
            <div style={{ marginTop: "0.6rem" }}>
              <label htmlFor="offer-input">Offer URL or the offer&apos;s text</label>
              <textarea
                id="offer-input"
                rows={8}
                value={input}
                maxLength={60_000}
                placeholder="https://justjoin.it/job-offer/… or paste the offer"
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) e.currentTarget.form?.requestSubmit();
                }}
              />
            </div>
          ) : (
            <div style={{ marginTop: "0.6rem" }}>
              <label htmlFor="offer-file">Offer file</label>
              <input
                id="offer-file"
                type="file"
                accept={ACCEPT}
                onChange={(e) => setFile(e.target.files?.[0] ?? null)}
              />
              <p className="hint">PDF, DOCX, Markdown, text or a saved web page.</p>
            </div>
          )}
        </fieldset>

        <fieldset>
          <legend>What to do</legend>
          <div className="choices">
            <label className="choice">
              <input type="radio" name="mode" checked={mode === "quick"} onChange={() => setMode("quick")} />
              <b>Quick check</b>
              <span className="hint">Analysis and match, then you decide whether to write.</span>
            </label>
            <label className="choice">
              <input type="radio" name="mode" checked={mode === "full"} onChange={() => setMode("full")} />
              <b>Full application</b>
              <span className="hint">A tailored CV and message, then your approval.</span>
            </label>
          </div>
        </fieldset>

        <div>
          <label htmlFor="profile">Models</label>
          <select id="profile" value={profile} onChange={(e) => setProfile(e.target.value)}>
            <option value="">Server default{models.data ? ` (${models.data.profile})` : ""}</option>
            {(models.data?.profiles ?? []).map((p) => (
              <option key={p} value={p}>
                Profile: {p}
              </option>
            ))}
          </select>
        </div>

        <details>
          <summary>Advanced</summary>
          <div className="stack" style={{ marginTop: "0.75rem" }}>
            <div>
              <label htmlFor="retrieval">Retrieval</label>
              <select
                id="retrieval"
                value={retrieval}
                onChange={(e) => setRetrieval(e.target.value as "graph" | "hybrid")}
              >
                <option value="graph">GraphRAG (knowledge graph + search)</option>
                <option value="hybrid">Hybrid search only</option>
              </select>
            </div>
            <p className="hint">A model per task (provider:model, alternatives separated by |); empty = the profile&apos;s.</p>
            {Object.entries(models.data?.tasks ?? {}).map(([task, t]) => (
              <div key={task}>
                <label htmlFor={`ov-${task}`}>{task}</label>
                <input
                  id={`ov-${task}`}
                  type="text"
                  value={overrides[task] ?? ""}
                  placeholder={[t.model, ...t.fallbacks].join("|")}
                  onChange={(e) => setOverrides({ ...overrides, [task]: e.target.value })}
                />
              </div>
            ))}
          </div>
        </details>

        {error ? (
          <p className="field-error" role="alert">
            {error}
          </p>
        ) : null}
        <div className="row">
          <button type="submit" className="btn primary" disabled={!ready || busy}>
            {busy ? "Starting…" : mode === "quick" ? "Start the quick check" : "Start the application"}
          </button>
        </div>
      </form>
      <EstimateBox mode={mode} profile={profile} overrides={chosen} />
    </div>
  );
}
