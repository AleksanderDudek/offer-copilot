"use client";

// AC7: the operator's view — cost and latency per task and model, rates, SLOs, alerts and the latest evaluations.
import { useState } from "react";
import { Banner } from "@/components/Banner";
import { api } from "@/lib/api";
import { figure, pct, usd, when } from "@/lib/format";
import { useLoad } from "@/lib/hooks";

const VALUE_LABELS: Record<string, string> = {
  time_to_first_event_p95_s: "First event, p95",
  time_to_decision_p50_s: "Time to a decision, p50",
  time_to_decision_p95_s: "Time to a decision, p95",
  cost_per_run_p50_usd: "Cost per run, p50",
  cost_per_run_p95_usd: "Cost per run, p95",
  run_error_rate: "Runs ending in an error",
  llm_fallback_rate: "Model calls on a fallback",
  reviewer_fail_rate: "Drafts failing review",
  guardrail_hits_per_run: "Guardrail events per run",
};

function show(metric: string, v: number | null | undefined): string {
  if (v == null) return "–";
  if (metric.endsWith("_usd")) return usd(v);
  if (metric.endsWith("_s")) return `${v.toFixed(1)} s`;
  if (metric.endsWith("_rate")) return pct(v);
  return v.toFixed(2);
}

const ms = (x: number | null) => (x == null ? "–" : `${(x / 1000).toFixed(1)} s`);

export default function DashboardPage() {
  const [days, setDays] = useState(30);
  const m = useLoad(`metrics:${days}`, () => api.metrics(days));
  const d = m.data;

  return (
    <div className="reveal">
      <header className="page-head">
        <div>
          <p className="kicker">Dashboard</p>
          <h1>How the copilot is doing</h1>
          <p className="lede">Cost, latency and quality over the last {days} days, against the targets in config/slo.yaml.</p>
        </div>
        <div>
          <label htmlFor="days">Window</label>
          <select id="days" value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {[1, 7, 30, 90].map((n) => (
              <option key={n} value={n}>
                {n} day{n > 1 ? "s" : ""}
              </option>
            ))}
          </select>
        </div>
      </header>
      {m.error ? (
        <Banner tone="bad" title="The metrics could not be loaded:">
          {m.error}
        </Banner>
      ) : null}
      {!d ? (
        m.loading ? <p className="hint">Loading…</p> : null
      ) : (
        <>
          {d.alerts.map((a) => (
            <Banner key={a.name} tone={a.severity === "critical" ? "bad" : a.severity === "warning" ? "warn" : "info"} title={`${a.name}:`}>
              {a.message} (now {show(a.metric, a.value)})
            </Banner>
          ))}
          <section className="card" aria-labelledby="runs-title">
            <h2 id="runs-title">Runs</h2>
            <div className="stat-grid">
              <div className="stat">
                <div className="v">{d.runs.total}</div>
                <div className="k">runs</div>
              </div>
              <div className="stat">
                <div className="v">{usd(d.runs.cost_total_usd, 2)}</div>
                <div className="k">spent</div>
              </div>
              {Object.entries(d.runs.by_status).map(([status, n]) => (
                <div className="stat" key={status}>
                  <div className="v">{n}</div>
                  <div className="k">{status.replace("_", " ")}</div>
                </div>
              ))}
            </div>
          </section>

          <section className="card" aria-labelledby="slo-title">
            <h2 id="slo-title">Service levels</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th scope="col">Measure</th>
                    <th scope="col" className="num">
                      Now
                    </th>
                    <th scope="col" className="num">
                      Target
                    </th>
                    <th scope="col">Met</th>
                  </tr>
                </thead>
                <tbody>
                  {d.slo.map((t) => (
                    <tr key={t.metric}>
                      <td>
                        {VALUE_LABELS[t.metric] ?? t.metric}
                        {t.description ? <div className="hint">{t.description}</div> : null}
                      </td>
                      <td className="num">{show(t.metric, t.value)}</td>
                      <td className="num">
                        {t.op} {show(t.metric, t.target)}
                      </td>
                      <td>
                        {t.met == null ? (
                          <span className="badge tone-mute">
                            <span aria-hidden="true">○</span> no data
                          </span>
                        ) : t.met ? (
                          <span className="badge tone-ok">
                            <span aria-hidden="true">✓</span> met
                          </span>
                        ) : (
                          <span className="badge tone-bad">
                            <span aria-hidden="true">✕</span> missed
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="card" aria-labelledby="llm-title">
            <h2 id="llm-title">Models by task</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th scope="col">Task</th>
                    <th scope="col">Model</th>
                    <th scope="col" className="num">
                      Calls
                    </th>
                    <th scope="col" className="num">
                      Cost
                    </th>
                    <th scope="col" className="num">
                      p50
                    </th>
                    <th scope="col" className="num">
                      p95
                    </th>
                    <th scope="col" className="num">
                      Fallback
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {d.llm.map((r) => (
                    <tr key={`${r.task}:${r.model}`}>
                      <td>{r.task}</td>
                      <td className="mono">{r.model}</td>
                      <td className="num">{r.calls}</td>
                      <td className="num">{usd(r.cost_usd)}</td>
                      <td className="num">{ms(r.latency_p50_ms)}</td>
                      <td className="num">{ms(r.latency_p95_ms)}</td>
                      <td className="num">{pct(r.fallback_rate)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <div className="grid-2" style={{ gridTemplateColumns: "1fr 1fr" }}>
            <section className="card" aria-labelledby="nodes-title">
              <h2 id="nodes-title">Steps</h2>
              <table>
                <thead>
                  <tr>
                    <th scope="col">Step</th>
                    <th scope="col" className="num">
                      p95
                    </th>
                    <th scope="col" className="num">
                      Budget
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {d.nodes.map((n) => (
                    <tr key={n.node}>
                      <td>
                        {n.node}
                        {n.over_budget ? <span className="badge tone-warn"> over budget</span> : null}
                      </td>
                      <td className="num">{ms(n.latency_p95_ms)}</td>
                      <td className="num">{ms(n.budget_ms)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
            <section className="card" aria-labelledby="evals-title">
              <h2 id="evals-title">Latest evaluations</h2>
              {d.evals.length ? (
                <ul className="reqs">
                  {d.evals.map((e) => (
                    <li key={e.kind} className="req">
                      <div>
                        <span className="req-name">{e.kind}</span>
                        <div className="hint">{when(e.created_at)}</div>
                      </div>
                      <div className="mono hint" style={{ gridColumn: "1 / -1" }}>
                        {Object.entries(e.aggregate ?? {})
                          .filter(([, v]) => typeof v === "number")
                          .slice(0, 6)
                          .map(([k, v]) => `${k} ${figure(v as number)}`)
                          .join(" · ")}
                      </div>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="hint">No evaluation results yet.</p>
              )}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
