// The history and run pages' GraphQL reads while runs exist: the list with its scores and costs, and one run with
// its match and usage.
import http from "k6/http";
import { check } from "k6";
import { BASE, DURATION, FAILED, HEADERS, seedRuns, VUS } from "./common.js";

export const options = {
  scenarios: { graphql: { executor: "constant-vus", vus: VUS, duration: DURATION } },
  setupTimeout: "300s",
  thresholds: {
    ...FAILED,
    "http_req_duration{name:graphql runs}": ["p(95)<500"],
    "http_req_duration{name:graphql run}": ["p(95)<500"],
  },
};

const LIST = "query { runs(limit: 20) { runId status title company matchScore costUsd createdAt } }";
const ONE =
  "query One($id: ID!) { run(id: $id) { runId status match { overallScore counts requirements { requirement status } }" +
  " usage { total { calls costUsd latencyMs } } } }";

export function setup() {
  return { ids: seedRuns(3) };
}

function query(body, name) {
  const r = http.post(`${BASE}/graphql`, JSON.stringify(body), { headers: HEADERS, tags: { name } });
  check(r, { [`${name}: 200 without errors`]: (res) => res.status === 200 && !res.json("errors") });
}

export default function (data) {
  query({ query: LIST }, "graphql runs");
  query({ query: ONE, variables: { id: data.ids[__ITER % data.ids.length] } }, "graphql run");
}
