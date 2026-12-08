"use client";

// AC1: before the first run, say what is missing and how to fix it, instead of an empty form failing later.
import Link from "next/link";
import type { Health, ProfileDocuments } from "@/lib/types";
import { Banner } from "./Banner";

export function needsProfile(health: Health | undefined): boolean {
  return Boolean(health && health.knowledge_base.ok !== false && health.knowledge_base.chunks === 0);
}

export function HealthHints({ health, docs }: { health?: Health; docs?: ProfileDocuments }) {
  if (!health) return null;
  const hints: React.ReactNode[] = [];
  if (!health.database.ok) {
    hints.push(
      <Banner key="db" tone="bad" title="The database is not reachable.">
        Start it (<code>docker compose up -d postgres</code>) and reload this page.
      </Banner>,
    );
  }
  const errors = health.models.issues.filter((i) => i.level === "error");
  const missingKeys = health.models.issues.filter((i) => i.level === "warning" && i.message.endsWith("is not set"));
  if (errors.length) {
    hints.push(
      <Banner key="models" tone="bad" title={`The model profile “${health.models.profile}” has problems:`}>
        <ul>
          {errors.slice(0, 5).map((i, n) => (
            <li key={n}>{[i.task, i.message].filter(Boolean).join(": ")}</li>
          ))}
        </ul>
      </Banner>,
    );
  }
  if (missingKeys.length) {
    const vars = [...new Set(missingKeys.map((i) => i.message.replace(/ is not set$/, "")))];
    hints.push(
      <Banner key="keys" tone="warn" title="A model provider has no key.">
        Set {vars.map((v, n) => [n ? ", " : "", <code key={v}>{v}</code>])} in <code>.env</code> and restart the API, or pick
        the <b>local</b> model profile below (models on your own machine).
      </Banner>,
    );
  }
  if (needsProfile(health)) {
    hints.push(
      <Banner key="profile" tone="warn" title="There is no profile yet.">
        Upload your CV on the <Link href="/me/">Profile</Link> page: every match and every sentence of the CV comes from it.
      </Banner>,
    );
  } else if (docs?.demo) {
    hints.push(
      <Banner key="demo" tone="info" title="You are using the demo profile.">
        Try a run now, or upload your own CV on the <Link href="/me/">Profile</Link> page to apply as yourself.
      </Banner>,
    );
  }
  if (health.knowledge_base.warning) {
    hints.push(
      <Banner key="kb" tone="warn" title="Knowledge base:">
        {health.knowledge_base.warning}
      </Banner>,
    );
  }
  return hints.length ? <div>{hints}</div> : null;
}
