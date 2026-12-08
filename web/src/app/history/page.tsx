"use client";

import { RunsTable } from "@/components/RunsTable";
import { api } from "@/lib/api";
import { useLoad } from "@/lib/hooks";

export default function HistoryPage() {
  const runs = useLoad("runs", () => api.runs(200));
  return (
    <div className="reveal">
      <header className="page-head">
        <div>
          <p className="kicker">History</p>
          <h1>Every run</h1>
          <p className="lede">Open a run to see its match, its draft and what it cost — or to finish a decision.</p>
        </div>
        <button type="button" className="btn small" onClick={runs.reload}>
          Refresh
        </button>
      </header>
      <section className="card">
        {runs.error ? (
          <p className="field-error" role="alert">
            {runs.error}
          </p>
        ) : runs.loading ? (
          <p className="hint">Loading…</p>
        ) : (
          <RunsTable runs={runs.data ?? []} caption="All runs, newest first" />
        )}
      </section>
    </div>
  );
}
