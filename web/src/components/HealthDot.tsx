"use client";

import { api } from "@/lib/api";
import { useInterval, useLoad } from "@/lib/hooks";

export function HealthDot() {
  const health = useLoad("health", api.health);
  useInterval(health.reload, 30_000);
  const h = health.data;
  const state = health.error ? "bad" : !h ? "" : h.status === "ok" ? "ok" : "warn";
  const text = health.error ? "API offline" : !h ? "checking…" : h.status === "ok" ? "ready" : "degraded";
  return (
    <span className="health" title={health.error ?? undefined}>
      <span className={`dot ${state}`} aria-hidden="true" />
      <span>{text}</span>
    </span>
  );
}
