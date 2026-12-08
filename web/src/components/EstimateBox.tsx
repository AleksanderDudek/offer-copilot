"use client";

// AC2: the expected cost (low–high) and time for the chosen mode and models, before anything is spent.
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { errorText, usd } from "@/lib/format";
import type { Estimate, Mode } from "@/lib/types";

export function EstimateBox({
  mode,
  profile,
  overrides,
}: {
  mode: Mode;
  profile: string;
  overrides: Record<string, string>;
}) {
  const [estimate, setEstimate] = useState<Estimate | null>(null);
  const [error, setError] = useState<string | null>(null);
  const key = JSON.stringify([mode, profile, overrides]);

  useEffect(() => {
    let live = true;
    const timer = setTimeout(() => {
      const [m, p, o] = JSON.parse(key) as [Mode, string, Record<string, string>];
      api.estimate({ mode: m, model_profile: p || null, model_overrides: o }).then(
        (e) => {
          if (!live) return;
          setEstimate(e);
          setError(null);
        },
        (err: unknown) => {
          if (!live) return;
          setEstimate(null);
          setError(errorText(err));
        },
      );
    }, 350);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [key]);

  return (
    <section className="card" aria-labelledby="estimate-title" aria-live="polite">
      <h3 id="estimate-title">Estimate</h3>
      {error ? (
        <p className="field-error" role="alert">
          {error}
        </p>
      ) : !estimate ? (
        <p className="hint">Estimating…</p>
      ) : (
        <>
          <p className="score">
            <span className="score-num" style={{ fontSize: "2.4rem" }}>
              {usd(estimate.cost_usd.expected, 3)}
            </span>
            <span className="score-of">expected</span>
          </p>
          <p className="muted">
            between {usd(estimate.cost_usd.low, 3)} and {usd(estimate.cost_usd.high, 3)} · about{" "}
            {Math.round(estimate.duration_s)} s · profile <b>{estimate.model_profile}</b>
          </p>
          {estimate.over_budget ? (
            <p className="field-error">A long offer may reach the per-run cost limit.</p>
          ) : null}
          <ul className="hint">
            {estimate.based_on_runs ? <li>From your last {estimate.based_on_runs} runs.</li> : null}
            {estimate.notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
