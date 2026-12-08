// Shared by the k6 scenarios (specs/012 AC7). Run them with loadtest/run.sh against scripts/e2e_server.py --load.
import http from "k6/http";
import { check } from "k6";

export const BASE = __ENV.BASE_URL || "http://127.0.0.1:8766";
const KEY = __ENV.LOAD_API_KEY; // from the environment only (run.sh passes it by name, never by value)
if (!KEY) throw new Error("LOAD_API_KEY is not set");
export const HEADERS = { "X-API-Key": KEY, "Content-Type": "application/json" };

export const VUS = Number(__ENV.VUS || 5);
export const DURATION = __ENV.DURATION || "30s";
// A run to approval makes its model calls one after another (extraction, matching, writing, review), each taking the
// server's --latency (2 s by default): the budget is the time to a decision a user would accept for that latency.
export const RUN_BUDGET_MS = Number(__ENV.RUN_BUDGET_MS || 30000);

// Thresholds every scenario shares: under 1 % failed requests, and over 99 % of checks passing. The second catches
// what HTTP status does not: GraphQL errors arrive with a 200, and a run that ends in error still streams with one.
export const FAILED = { http_req_failed: ["rate<0.01"], checks: ["rate>0.99"] };

const OFFER =
  "Senior AI Engineer at Acme. Requirements: Python, LangGraph, Rust. Nice to have: PostgreSQL. " +
  "B2B, remote, salary 25-30k PLN. We offer interesting work. ".repeat(6);

let started = 0; // per VU; __ITER does not exist in setup()

/** Start a full run; every offer differs a little, so nothing downstream can answer from a cache. */
export function startRun() {
  started += 1;
  const input = `${OFFER}\nReference: LT-${__VU}-${started}-${Date.now()}`;
  const r = http.post(`${BASE}/runs`, JSON.stringify({ input }), { headers: HEADERS, tags: { name: "POST /runs" } });
  check(r, { "run accepted (202)": (res) => res.status === 202 });
  return r.status === 202 ? r.json("run_id") : null;
}

/** The run's events; the response ends when the run rests, so its duration is the time to the decision. */
export function follow(runId, name, after = null) {
  const query = after === null ? "" : `?after=${after}`;
  const r = http.get(`${BASE}/runs/${runId}/events${query}`, { headers: HEADERS, timeout: "300s", tags: { name } });
  const events = r.body ? [...r.body.matchAll(/^event: (.+)$/gm)].map((m) => m[1]) : [];
  check(r, { "run rests at approval": () => r.status === 200 && events[events.length - 1] === "awaiting_approval" });
  return events;
}

export function approve(runId) {
  const r = http.post(`${BASE}/runs/${runId}/resume`, JSON.stringify({ action: "approve" }), {
    headers: HEADERS,
    tags: { name: "POST /runs/{id}/resume" },
  });
  check(r, { "approval accepted (202)": (res) => res.status === 202 });
}

/** Runs waiting at approval, for the read-only scenarios. */
export function seedRuns(n) {
  const ids = [];
  for (let i = 0; i < n; i++) {
    const id = startRun();
    if (id) {
      follow(id, "seed");
      ids.push(id);
    }
  }
  if (ids.length === 0) throw new Error("could not start a run: is the load server up and the key right?");
  return ids;
}
