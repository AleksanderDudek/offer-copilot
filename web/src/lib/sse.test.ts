import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import { followRun, parseFrames } from "./sse";
import { json, sse } from "./test-helpers";

describe("parseFrames", () => {
  it("parses id, event and data; skips comments; keeps an unfinished frame", () => {
    const { frames, rest } = parseFrames(
      'retry: 3000\n\n: ping\n\nid: 4\nevent: node_started\ndata: {"seq": 4}\n\nevent: draft_delta\ndata: {"te',
    );
    expect(frames).toEqual([{ id: "4", event: "node_started", data: '{"seq": 4}' }]);
    expect(rest).toBe('event: draft_delta\ndata: {"te');
  });

  it("joins multi-line data and accepts CRLF", () => {
    const { frames } = parseFrames("event: x\r\ndata: a\r\ndata:b\r\n\r\n");
    expect(frames).toEqual([{ id: undefined, event: "x", data: "a\nb" }]);
  });

  it("defaults the event name to message", () => {
    expect(parseFrames("data: 1\n\n").frames[0]?.event).toBe("message");
  });
});

const frame = (event: string, data: Record<string, unknown>, id?: number) =>
  `${id != null ? `id: ${id}\n` : ""}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

describe("followRun", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reads frames split across chunks and stops at a resting event", async () => {
    const body = frame("node_started", { seq: 1, node: "writer" }, 1) + frame("awaiting_approval", { seq: 2 }, 2);
    const fetchImpl = vi.fn(async (req: Request) => req && sse([body.slice(0, 17), body.slice(17, 50), body.slice(50)]));
    const seen: string[] = [];
    const last = await followRun("r1", {
      onEvent: (type) => seen.push(type),
      stillRunning: async () => true,
      fetchImpl: fetchImpl as typeof fetch,
    });
    expect(seen).toEqual(["node_started", "awaiting_approval"]);
    expect(last).toBe(2);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    const req = fetchImpl.mock.calls[0]?.[0] as Request;
    expect(new URL(req.url).pathname).toBe("/runs/r1/events");
    expect(new URL(req.url).searchParams.get("after")).toBe("0");
    expect(req.headers.get("accept")).toBe("text/event-stream");
  });

  it("reconnects after a drop from the last stored seq (live-only events do not move it)", async () => {
    const responses = [
      () => sse([frame("node_started", { seq: 5, node: "writer" }, 5) + frame("draft_delta", { text: "x" })]),
      () => {
        throw new TypeError("network down");
      },
      () => sse([frame("done", { seq: 6, approved: true }, 6)]),
    ];
    const urls: string[] = [];
    const fetchImpl = vi.fn(async (req: Request) => {
      urls.push(req.url);
      return responses.shift()!();
    });
    const states: string[] = [];
    const sleeps: number[] = [];
    const last = await followRun("r1", {
      after: 4,
      onEvent: () => {},
      onState: (s) => states.push(s),
      stillRunning: async () => true,
      fetchImpl: fetchImpl as unknown as typeof fetch,
      sleep: async (ms) => void sleeps.push(ms),
    });
    expect(last).toBe(6);
    expect(urls.map((u) => new URL(u).searchParams.get("after"))).toEqual(["4", "5", "5"]);
    expect(states).toEqual(["live", "reconnecting", "reconnecting", "live", "closed"]);
    expect(sleeps).toEqual([1000, 2000]);
  });

  it("a replayed resting event does not end the follow when the run went on after it", async () => {
    const replay = frame("awaiting_approval", { seq: 5 }, 5) + frame("node_started", { seq: 6, node: "writer" }, 6);
    const fetchImpl = vi.fn(async () => sse([replay]));
    const stillRunning = vi.fn(async () => false);
    await followRun("r1", { onEvent: () => {}, stillRunning, fetchImpl: fetchImpl as unknown as typeof fetch });
    expect(stillRunning).toHaveBeenCalledTimes(1); // asked, instead of trusting the old awaiting_approval
  });

  it("stops when the stream ends and the run no longer runs", async () => {
    const fetchImpl = vi.fn(async () => sse([": ping\n\n"]));
    const stillRunning = vi.fn(async () => false);
    await followRun("r1", { onEvent: () => {}, stillRunning, fetchImpl: fetchImpl as unknown as typeof fetch });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(stillRunning).toHaveBeenCalledTimes(1);
  });

  it("gives up on a 4xx with the API's sentence", async () => {
    const fetchImpl = vi.fn(async () => json({ detail: "run not found: r9" }, 404));
    await expect(
      followRun("r9", { onEvent: () => {}, stillRunning: async () => true, fetchImpl: fetchImpl as unknown as typeof fetch }),
    ).rejects.toEqual(new ApiError(404, "run not found: r9"));
  });

  it("stops when aborted", async () => {
    const ctl = new AbortController();
    const fetchImpl = vi.fn(async () => {
      ctl.abort();
      throw new DOMException("aborted", "AbortError");
    });
    const last = await followRun("r1", {
      after: 3,
      onEvent: () => {},
      stillRunning: async () => true,
      signal: ctl.signal,
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    expect(last).toBe(3);
  });
});
