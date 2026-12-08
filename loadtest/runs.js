// Parallel runs: start → follow to approval (the whole SSE response) → approve. Ramps to VUS virtual users.
import { sleep } from "k6";
import { approve, DURATION, FAILED, follow, RUN_BUDGET_MS, startRun, VUS } from "./common.js";

export const options = {
  scenarios: {
    runs: {
      executor: "ramping-vus",
      stages: [
        { duration: "10s", target: VUS },
        { duration: DURATION, target: VUS },
        { duration: "5s", target: 0 },
      ],
      gracefulRampDown: "120s", // a run in flight finishes instead of counting as a failure
    },
  },
  thresholds: {
    ...FAILED,
    "http_req_duration{name:POST /runs}": ["p(95)<500"],
    "http_req_duration{name:POST /runs/{id}/resume}": ["p(95)<500"],
    "http_req_duration{name:run to approval}": [`p(95)<${RUN_BUDGET_MS}`],
  },
};

export default function () {
  const runId = startRun();
  if (!runId) return;
  follow(runId, "run to approval");
  approve(runId);
  sleep(1);
}
