// AC5: a quick check stops after the match and asks whether to write the application.
import type { RunDetail } from "@/lib/types";

export function TriageBar({ run, busy, onDecide }: { run: RunDetail; busy: boolean; onDecide: (a: "draft" | "stop") => void }) {
  const missing = run.awaiting?.match?.missing_required ?? [];
  return (
    <div className="banner tone-warn" role="status">
      <div className="banner-text">
        <b>Quick check done{run.match ? `: ${run.match.overall_score}/100` : ""}.</b> Write the application for this
        offer?
        {missing.length ? (
          <div className="hint" style={{ color: "inherit" }}>
            Missing required: {missing.join(", ")}
          </div>
        ) : null}
      </div>
      <div className="row">
        <button type="button" className="btn primary" disabled={busy} onClick={() => onDecide("draft")}>
          Write the application
        </button>
        <button type="button" className="btn" disabled={busy} onClick={() => onDecide("stop")}>
          Skip this offer
        </button>
      </div>
    </div>
  );
}
