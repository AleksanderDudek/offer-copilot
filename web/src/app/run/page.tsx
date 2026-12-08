"use client";

// The run page (/run/?id=…): follows a run over the event stream (AC3), shows the offer, the match (AC4) and the
// draft, and takes the decisions (AC5), the result actions and Retry (AC6).
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useReducer, useRef, useState } from "react";
import { Banner } from "@/components/Banner";
import { DraftEditor, LiveDraft, type Decision } from "@/components/DraftEditor";
import { MatchTable } from "@/components/MatchTable";
import { OfferCard } from "@/components/OfferCard";
import { RunBadge } from "@/components/StatusBadge";
import { Timeline } from "@/components/Timeline";
import { TriageBar } from "@/components/TriageBar";
import { api, type ResumeRequest } from "@/lib/api";
import { errorText, safeHref, usd, when } from "@/lib/format";
import { draftModels, initialView, reduce, STEPS } from "@/lib/run";
import { followRun, REST_EVENTS, type StreamState } from "@/lib/sse";
import type { RunDetail } from "@/lib/types";

export default function RunPage() {
  return (
    <Suspense fallback={<p className="hint">Loading the run…</p>}>
      <RunFromQuery />
    </Suspense>
  );
}

function RunFromQuery() {
  const id = useSearchParams().get("id");
  if (!id) {
    return (
      <Banner tone="warn" title="No run selected.">
        Start one on the <Link href="/">New run</Link> page or open one from the <Link href="/history/">History</Link>.
      </Banner>
    );
  }
  return <RunScreen key={id} id={id} />;
}

const LABEL: Record<string, string> = Object.fromEntries(STEPS.map((s) => [s.key, s.label]));
const WAITING_PREFIX = "● ";

function RunScreen({ id }: { id: string }) {
  const [run, setRun] = useState<RunDetail | null>(null);
  const [view, dispatch] = useReducer(
    (v: ReturnType<typeof initialView>, [type, data]: [string, Record<string, unknown>]) => reduce(v, type, data),
    undefined,
    initialView,
  );
  const [stream, setStream] = useState<StreamState>("closed");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [notify, setNotify] = useState<NotificationPermission | "unsupported">(() =>
    typeof window !== "undefined" && "Notification" in window ? Notification.permission : "unsupported",
  );
  const following = useRef<AbortController | null>(null);
  const seq = useRef(0);
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mounted = useRef(false);
  const latest = useRef(0); // only the newest GET /runs/{id} may set the run: answers can arrive out of order

  const refresh = useCallback(async () => {
    const n = ++latest.current;
    try {
      const r = await api.run(id);
      if (n === latest.current && mounted.current) {
        setRun(r);
        setError(null);
      }
    } catch (err) {
      if (n === latest.current && mounted.current) setError(errorText(err));
    }
  }, [id]);

  const follow = useCallback(
    (after: number) => {
      following.current?.abort();
      const ctl = new AbortController();
      following.current = ctl;
      followRun(id, {
        after,
        signal: ctl.signal,
        onState: setStream,
        stillRunning: async () => (await api.run(id)).status === "running",
        onEvent: (type, data) => {
          if (typeof data.seq === "number") seq.current = Math.max(seq.current, data.seq);
          dispatch([type, data]);
          const node = typeof data.node === "string" ? (LABEL[data.node] ?? data.node) : "";
          if (type === "node_started") setNotice(`${node}: started`);
          if (type === "node_finished") {
            setNotice(`${node}: ${data.error ? "failed" : "finished"}`);
            if (refreshTimer.current) clearTimeout(refreshTimer.current);
            refreshTimer.current = setTimeout(() => void refresh(), 150); // the offer and the match appear early
          }
          if (REST_EVENTS.has(type)) void refresh(); // the stored state replaces anything streamed (AC5)
        },
      })
        .then(() => {
          if (!ctl.signal.aborted) void refresh();
        })
        .catch((err: unknown) => {
          if (!ctl.signal.aborted) setError(errorText(err));
        });
    },
    [id, refresh],
  );

  useEffect(() => {
    mounted.current = true;
    const n = ++latest.current;
    const current = () => mounted.current && n === latest.current;
    api.run(id).then(
      (r) => current() && setRun(r),
      (err: unknown) => current() && setError(errorText(err)),
    );
    follow(0); // replays what happened, then follows until the run rests
    return () => {
      mounted.current = false;
      following.current?.abort();
      if (refreshTimer.current) clearTimeout(refreshTimer.current);
    };
  }, [id, follow]);

  // A decision is waiting: say it in the tab title and, if allowed, with a notification.
  const status = run?.status;
  const waiting = status === "awaiting_approval" || status === "awaiting_triage";
  const previous = useRef<string | undefined>(undefined);
  useEffect(() => {
    const base = document.title.replace(WAITING_PREFIX, "");
    document.title = waiting ? WAITING_PREFIX + base : base;
    if (waiting && previous.current === "running" && "Notification" in window && Notification.permission === "granted") {
      try {
        new Notification("Offer Copilot", {
          body: status === "awaiting_triage" ? "Quick check done: write the application?" : "The draft is ready for your approval.",
        });
      } catch {
        /* Android Chrome: only a service worker may notify; the tab title still says it */
      }
    }
    previous.current = status;
  }, [waiting, status]);
  useEffect(() => {
    return () => {
      document.title = document.title.replace(WAITING_PREFIX, "");
    };
  }, []);

  async function resume(body: ResumeRequest, said: string) {
    setBusy(true);
    try {
      await api.resume(id, body);
      if (!mounted.current) return; // left the page meanwhile: start no stream
      setNotice(said);
      setRun((r) => (r ? { ...r, status: "running", error: null } : r));
      follow(seq.current);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  const decide = (d: Decision) =>
    d.action === "reject"
      ? resume({ action: "reject" }, "Rejected")
      : d.action === "approve"
        ? resume({ action: "approve", edits: d.edits }, "Approved: saving")
        : resume({ action: "revise", edits: d.edits, feedback: d.feedback }, "Sent to the writer");

  async function retry() {
    setBusy(true);
    try {
      await api.retry(id);
      if (!mounted.current) return;
      setRun((r) => (r ? { ...r, status: "running", error: null } : r));
      follow(seq.current);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  async function download() {
    try {
      const text = await api.cv(id);
      const url = URL.createObjectURL(new Blob([text], { type: "text/markdown" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = `cv-${id}.md`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(errorText(err));
    }
  }

  if (!run && error) {
    return (
      <Banner tone="bad" title="This run could not be opened.">
        {error} <Link href="/history/">Back to the history</Link>
      </Banner>
    );
  }
  if (!run) return <p className="hint">Loading the run…</p>;

  const atRest = run.status !== "running";
  const cost = atRest ? Math.max(run.usage.total.cost_usd, view.cost) : view.cost;
  const calls = atRest ? Math.max(run.usage.total.calls, view.calls) : view.calls;
  const trace = safeHref(run.trace_url);
  // the streamed draft only while the writer writes: after a resume the old round's text is not "being written"
  const live = run.status === "running" && view.steps.writer?.state === "running" && view.live.key !== null;

  return (
    <div>
      <p className="visually-hidden" aria-live="polite">
        {notice}
      </p>
      <header className="page-head">
        <div>
          <p className="kicker">
            {run.mode === "quick" ? "Quick check" : "Full application"} · {when(run.created_at)}
          </p>
          <h1>{run.offer?.title ?? "Reading the offer…"}</h1>
          <div className="row">
            <RunBadge status={run.status} />
            {stream === "reconnecting" ? <span className="badge tone-warn">Reconnecting…</span> : null}
            {trace ? (
              <a href={trace} target="_blank" rel="noopener noreferrer">
                trace<span className="visually-hidden"> (opens in a new tab)</span> ↗
              </a>
            ) : null}
          </div>
        </div>
        {waiting && notify === "default" ? (
          <button
            type="button"
            className="btn small"
            onClick={async () => setNotify(await Notification.requestPermission())}
          >
            Notify me when a decision waits
          </button>
        ) : null}
      </header>

      {error ? (
        <Banner tone="bad" title="That did not work:">
          {error}
        </Banner>
      ) : null}
      {run.status === "error" ? (
        <Banner
          tone="bad"
          title="The run stopped."
          actions={
            run.next.length ? (
              <button type="button" className="btn primary" disabled={busy} onClick={retry}>
                Retry from the last step
              </button>
            ) : null
          }
        >
          {run.error ?? "An error ended the run."}
        </Banner>
      ) : null}
      {run.status === "awaiting_triage" ? <TriageBar run={run} busy={busy} onDecide={(a) => resume({ action: a }, a === "draft" ? "Writing the application" : "Skipped")} /> : null}
      {run.status === "awaiting_approval" ? (
        <Banner tone="warn" title="Your turn.">
          Review the CV and the message, edit them if needed, then approve, ask for changes or reject.
        </Banner>
      ) : null}
      {run.status === "done" ? (
        <Banner tone="ok" title="Saved to your applications.">
          <Link href="/tracker/">Open the tracker →</Link>
        </Banner>
      ) : null}
      {run.status === "rejected" ? <Banner tone="info" title="Rejected.">Nothing was saved.</Banner> : null}
      {run.status === "stopped" ? (
        <Banner tone="info" title="Skipped.">
          No application was written for this offer.
        </Banner>
      ) : null}

      <div className="run-layout">
        <aside className="sticky" aria-label="Progress">
          <section className="card">
            <dl className="meter">
              <div>
                <dt>Cost</dt>
                <dd>{usd(cost)}</dd>
              </div>
              <div>
                <dt>Model calls</dt>
                <dd>{calls}</dd>
              </div>
              <div>
                <dt>Guardrails</dt>
                <dd>{view.guardrails}</dd>
              </div>
            </dl>
            <Timeline view={view} mode={run.mode} />
            <details>
              <summary>Activity ({view.log.length})</summary>
              <ol className="log">
                {view.log.map((l, i) => (
                  <li key={i} className={`k-${l.kind}`}>
                    {l.text}
                  </li>
                ))}
              </ol>
            </details>
          </section>
        </aside>
        <div>
          {run.offer ? <OfferCard offer={run.offer} /> : null}
          {run.match ? <MatchTable match={run.match} evidence={run.evidence} /> : null}
          {live ? (
            <LiveDraft text={view.live.text} models={draftModels(run)} />
          ) : run.draft ? (
            <DraftEditor
              key={`${run.run_id}:${run.draft.revision}:${run.status}`}
              run={run}
              busy={busy}
              onDecide={decide}
              onDownload={download}
            />
          ) : null}
          {!run.offer && run.status === "running" ? (
            <div className="card empty">
              <h2>Reading the offer…</h2>
              <p>The steps on the left show what happens now.</p>
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
