"use client";

// AC5/AC6: the stored draft — editable only while the run waits for approval — with a live preview, the
// message's word count against 120, the reviewer's remarks and the decisions; after approval: copy, download,
// print. A streamed (possibly partial) draft is never editable: see LiveDraft.
import Link from "next/link";
import { useState } from "react";
import { countWords, draftModels, MESSAGE_WORD_LIMIT, splitDraft } from "@/lib/run";
import { pct } from "@/lib/format";
import type { RunDetail } from "@/lib/types";
import { AiNote } from "./AiNote";
import { Markdown } from "./Markdown";

export type Decision =
  | { action: "approve"; edits: Record<string, string> }
  | { action: "revise"; edits: Record<string, string>; feedback: string }
  | { action: "reject" };

export function DraftEditor({
  run,
  busy,
  onDecide,
  onDownload,
}: {
  run: RunDetail;
  busy: boolean;
  onDecide: (d: Decision) => void;
  onDownload: () => void;
}) {
  const draft = run.draft!;
  const [cv, setCv] = useState(draft.cv_markdown);
  const [message, setMessage] = useState(draft.recruiter_message);
  const [feedback, setFeedback] = useState("");
  const [asking, setAsking] = useState(false);
  const [confirmReject, setConfirmReject] = useState(false);
  const [copied, setCopied] = useState<"" | "done" | "select">("");
  const waiting = run.status === "awaiting_approval";
  const left = run.awaiting?.revisions_left;
  const words = countWords(message);
  const edits: Record<string, string> = {};
  if (cv !== draft.cv_markdown) edits.cv_markdown = cv;
  if (message !== draft.recruiter_message) edits.recruiter_message = message;
  const review = run.review;

  return (
    <section className="card" aria-labelledby="draft-title">
      <div className="card-head">
        <div>
          <p className="kicker">The draft</p>
          <h2 id="draft-title">
            Version {draft.revision + 1}{" "}
            <span className="hint">
              · {draft.language === "pl" ? "Polish" : "English"} · {run.review_rounds} review round(s)
            </span>
          </h2>
        </div>
        {waiting && Object.keys(edits).length ? <span className="badge tone-info">Edited</span> : null}
      </div>

      <AiNote models={draftModels(run)} />

      {review ? (
        <div className={`banner tone-${review.passed ? "ok" : "warn"}`} role="note">
          <div className="banner-text">
            <b>Reviewer: {review.passed ? "passed" : "has remarks"}</b> · grounding {pct(review.grounding_score)} ·
            coverage {pct(review.coverage)}
            {review.issues.length ? (
              <ul>
                {review.issues.map((x, i) => (
                  <li key={i}>
                    <b>{x.severity}</b> — {x.message}
                    {x.quote ? <i> “{x.quote}”</i> : null}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        </div>
      ) : null}

      <div className="editor">
        <div>
          <label htmlFor="cv-edit">CV (Markdown)</label>
          <textarea
            id="cv-edit"
            className="mono"
            rows={22}
            value={cv}
            readOnly={!waiting}
            onChange={(e) => setCv(e.target.value)}
          />
        </div>
        <div>
          <span className="label" id="cv-preview-label">
            Preview
          </span>
          <div className="preview print-cv" role="region" aria-labelledby="cv-preview-label" tabIndex={0}>
            <Markdown text={cv} />
          </div>
        </div>
      </div>

      <div style={{ marginTop: "1rem" }}>
        <div className="spread">
          <label htmlFor="msg-edit">Message to the recruiter</label>
          <span className={`count${words > MESSAGE_WORD_LIMIT ? " over" : ""}`} aria-live="polite">
            {words} / {MESSAGE_WORD_LIMIT} words{words > MESSAGE_WORD_LIMIT ? " — too long" : ""}
          </span>
        </div>
        <textarea
          id="msg-edit"
          rows={6}
          value={message}
          readOnly={!waiting}
          onChange={(e) => setMessage(e.target.value)}
        />
      </div>

      {waiting ? (
        <div className="stack" style={{ marginTop: "1rem" }}>
          <div className="row">
            <button
              type="button"
              className="btn primary"
              disabled={busy}
              onClick={() => onDecide({ action: "approve", edits })}
            >
              ✓ Approve{Object.keys(edits).length ? " with my edits" : ""}
            </button>
            <button
              type="button"
              className="btn"
              disabled={busy || left === 0}
              aria-expanded={asking}
              aria-controls="feedback-box"
              onClick={() => setAsking(!asking)}
            >
              ↻ Request changes
            </button>
            {confirmReject ? (
              <>
                <button type="button" className="btn danger" disabled={busy} onClick={() => onDecide({ action: "reject" })}>
                  Yes, reject — save nothing
                </button>
                <button type="button" className="btn ghost" onClick={() => setConfirmReject(false)}>
                  Keep it
                </button>
              </>
            ) : (
              <button type="button" className="btn danger" disabled={busy} onClick={() => setConfirmReject(true)}>
                ✕ Reject
              </button>
            )}
            {left != null ? <span className="hint">{left} revision(s) left</span> : null}
          </div>
          {asking ? (
            <div id="feedback-box" className="stack">
              <label htmlFor="feedback">What should change?</label>
              <textarea
                id="feedback"
                rows={3}
                maxLength={4000}
                value={feedback}
                onChange={(e) => setFeedback(e.target.value)}
                placeholder="e.g. lead with the RAG project, shorter message"
              />
              <div className="row">
                <button
                  type="button"
                  className="btn primary"
                  disabled={busy || !feedback.trim()}
                  onClick={() => onDecide({ action: "revise", edits, feedback: feedback.trim() })}
                >
                  Send to the writer
                </button>
              </div>
            </div>
          ) : null}
        </div>
      ) : run.status === "done" ? (
        <div className="row" style={{ marginTop: "1rem" }}>
          <button
            type="button"
            className="btn"
            onClick={async () => {
              try {
                await navigator.clipboard.writeText(message);
                setCopied("done");
              } catch {
                // no clipboard API (plain http on another host) or permission refused: select it for Ctrl+C
                const box = document.getElementById("msg-edit");
                if (box instanceof HTMLTextAreaElement) {
                  box.focus();
                  box.select();
                }
                setCopied("select");
              }
            }}
          >
            {copied === "done" ? "✓ Copied" : copied === "select" ? "Selected: press Ctrl+C" : "Copy the message"}
          </button>
          <button type="button" className="btn" onClick={onDownload}>
            Download the CV (.md)
          </button>
          <button type="button" className="btn" onClick={() => window.print()}>
            Print / save as PDF
          </button>
          <Link className="btn ghost" href="/tracker/">
            Open the tracker →
          </Link>
        </div>
      ) : null}
    </section>
  );
}

/** The draft as the writer writes it: read-only, replaced by the stored draft when the run comes to rest. */
export function LiveDraft({ text, models }: { text: string; models: string[] }) {
  const { cv, message } = splitDraft(text);
  return (
    <section className="card" aria-labelledby="live-title" aria-busy="true">
      <div className="card-head">
        <h2 id="live-title">The draft</h2>
        <span className="writing">writing</span>
      </div>
      <AiNote models={models} />
      <div className="editor">
        <div>
          <label htmlFor="cv-live">CV (Markdown)</label>
          <textarea id="cv-live" className="mono" rows={18} value={cv} readOnly />
        </div>
        <div>
          <label htmlFor="msg-live">Message to the recruiter</label>
          <textarea id="msg-live" rows={8} value={message} readOnly />
        </div>
      </div>
    </section>
  );
}
