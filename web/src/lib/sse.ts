// Server-sent events over `fetch` streaming. EventSource cannot send headers, and an API key travels in
// X-API-Key; this reader also resumes after a drop from the last stored event (`?after=<seq>`).
import { ApiError, authFetch } from "./api";

export interface Frame {
  id?: string;
  event: string;
  data: string;
}

/** Splits a text buffer into complete frames; `rest` is an unfinished frame to keep for the next chunk. */
export function parseFrames(buffer: string): { frames: Frame[]; rest: string } {
  const text = buffer.replace(/\r\n?/g, "\n");
  const blocks = text.split("\n\n");
  const rest = blocks.pop() ?? "";
  const frames: Frame[] = [];
  for (const block of blocks) {
    let event = "message";
    let id: string | undefined;
    const data: string[] = [];
    for (const line of block.split("\n")) {
      if (!line || line.startsWith(":")) continue; // comment (": ping") or empty
      const colon = line.indexOf(":");
      const field = colon < 0 ? line : line.slice(0, colon);
      let value = colon < 0 ? "" : line.slice(colon + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") event = value;
      else if (field === "data") data.push(value);
      else if (field === "id") id = value;
      // "retry" and unknown fields: ignored (the back-off below is ours)
    }
    if (data.length) frames.push({ id, event, data: data.join("\n") });
  }
  return { frames, rest };
}

/** The run comes to rest after these: the server ends the stream (open a new one after resuming). */
export const REST_EVENTS = new Set(["awaiting_triage", "awaiting_approval", "done", "error"]);

export type StreamState = "live" | "reconnecting" | "closed";

export interface FollowOptions {
  /** Replay events after this seq (0: from the start). */
  after?: number;
  onEvent: (type: string, data: Record<string, unknown>) => void;
  onState?: (state: StreamState) => void;
  /** Asked after a stream ends without a resting event: true when the run still runs (reconnect). */
  stillRunning: () => Promise<boolean>;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
  sleep?: (ms: number) => Promise<void>;
}

const BACKOFF_MS = [1000, 2000, 3000, 5000];

/**
 * Follows a run until it rests (a resting event), the run is no longer running, or `signal` aborts.
 * Returns the last stored seq seen, to resume from after the user decides.
 */
export async function followRun(runId: string, opts: FollowOptions): Promise<number> {
  const sleep = opts.sleep ?? ((ms) => new Promise((r) => setTimeout(r, ms)));
  let after = opts.after ?? 0;
  let failures = 0;
  while (!opts.signal?.aborted) {
    let rested = false;
    try {
      const url = new URL(`/runs/${encodeURIComponent(runId)}/events`, baseHref());
      url.searchParams.set("after", String(after));
      const res = await authFetch(
        new Request(url, { headers: { Accept: "text/event-stream" }, signal: opts.signal }),
        opts.fetchImpl,
      );
      if (!res.ok || !res.body) {
        const body = await res.json().catch(() => ({}));
        const detail = typeof body?.detail === "string" ? body.detail : res.statusText;
        // 4xx (not found, no access): reconnecting cannot help
        if (res.status >= 400 && res.status < 500 && res.status !== 429) throw new ApiError(res.status, detail);
        throw new Error(detail);
      }
      opts.onState?.("live");
      const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        const parsed = parseFrames(buffer + value);
        buffer = parsed.rest;
        for (const frame of parsed.frames) {
          const data = safeJson(frame.data);
          failures = 0;
          opts.onEvent(frame.event, data);
          if (typeof data.seq === "number") {
            after = Math.max(after, data.seq);
            // at rest only if the LAST stored event is a resting one: a replay of a resumed run passes old ones
            rested = REST_EVENTS.has(frame.event);
          }
        }
      }
    } catch (err) {
      if (opts.signal?.aborted) break;
      if (err instanceof ApiError && err.status !== 0) {
        opts.onState?.("closed");
        throw err;
      }
      opts.onState?.("reconnecting");
      await sleep(BACKOFF_MS[Math.min(failures++, BACKOFF_MS.length - 1)]);
      continue;
    }
    if (rested || opts.signal?.aborted || !(await opts.stillRunning().catch(() => true))) break;
    opts.onState?.("reconnecting"); // the stream ended while the run still runs (proxy timeout, restart)
    await sleep(BACKOFF_MS[Math.min(failures++, BACKOFF_MS.length - 1)]);
  }
  opts.onState?.("closed");
  return after;
}

function baseHref(): string {
  return globalThis.location?.href ?? "http://localhost/";
}

function safeJson(text: string): Record<string, unknown> {
  try {
    const value: unknown = JSON.parse(text);
    return typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}
