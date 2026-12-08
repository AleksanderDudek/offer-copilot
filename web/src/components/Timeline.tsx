import { STEPS, type RunView } from "@/lib/run";
import { seconds, usd } from "@/lib/format";
import { STEP } from "./StatusBadge";
import type { Mode } from "@/lib/types";

/** AC3: the steps of the run with their state, time and cost — a ledger, newest state per step. */
export function Timeline({ view, mode }: { view: RunView; mode: Mode }) {
  const steps = STEPS.filter((s) => !s.quickOnly || mode === "quick");
  return (
    <ol className="ledger" aria-label="Steps">
      {steps.map((s) => {
        const step = view.steps[s.key];
        const state = step?.state ?? "pending";
        const [icon, text, tone] = STEP[state];
        return (
          <li key={s.key} className={`state-${state}`}>
            <span className={`mark tone-${tone}`} aria-hidden="true">
              {icon}
            </span>
            <div>
              <div className="step-name">
                {s.label}
                {step && step.runs > 1 ? <span className="hint"> ×{step.runs}</span> : null}
              </div>
              <div className="hint">
                <span className="visually-hidden">{text}. </span>
                {state === "running" ? "working…" : state === "waiting" ? "waiting for you" : s.sub}
              </div>
              {step && step.ms > 0 ? (
                <div className="step-meta">
                  {seconds(step.ms)} · {usd(step.cost)}
                </div>
              ) : null}
              {step?.error ? <div className="step-error">{step.error}</div> : null}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
