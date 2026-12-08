"use client";

import Link from "next/link";
import { HealthHints, needsProfile } from "@/components/HealthHints";
import { NewRunForm } from "@/components/NewRunForm";
import { RunsTable } from "@/components/RunsTable";
import { api } from "@/lib/api";
import { useLoad } from "@/lib/hooks";

export default function Home() {
  const health = useLoad("health", api.health);
  const docs = useLoad("docs", api.documents);
  const runs = useLoad("runs", () => api.runs(5));

  return (
    <div className="reveal">
      <header className="page-head">
        <div>
          <p className="kicker">New run</p>
          <h1>Read the offer, match the evidence, write it well.</h1>
          <p className="lede">
            Paste an offer. The copilot checks it against your profile, shows every match with its source, and drafts a
            CV and a message that only use what you have actually done. Nothing is saved until you approve.
          </p>
        </div>
      </header>
      {health.error ? (
        <div className="banner tone-bad" role="alert">
          <div className="banner-text">
            <b>The API is not reachable.</b> {health.error}
          </div>
        </div>
      ) : null}
      <HealthHints health={health.data} docs={docs.data} />
      {needsProfile(health.data) ? null : <NewRunForm />}
      <section className="card" aria-labelledby="recent-title">
        <div className="card-head">
          <h2 id="recent-title">Recent runs</h2>
          <Link href="/history/">All runs →</Link>
        </div>
        {runs.error ? <p className="field-error">{runs.error}</p> : <RunsTable runs={runs.data ?? []} caption="Recent runs" />}
      </section>
    </div>
  );
}
