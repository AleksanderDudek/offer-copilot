// Many clients replaying the events of a finished run at once (a page reload, a reconnect after the network dropped).
import { DURATION, FAILED, follow, seedRuns, VUS } from "./common.js";

export const options = {
  scenarios: { sse: { executor: "constant-vus", vus: VUS, duration: DURATION } },
  setupTimeout: "300s",
  thresholds: {
    ...FAILED,
    "http_req_duration{name:SSE replay}": ["p(95)<1000"],
  },
};

export function setup() {
  return { id: seedRuns(1)[0] };
}

export default function (data) {
  follow(data.id, "SSE replay", 0);
}
