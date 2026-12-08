import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, authFetch, describe as describeError, getKey, makeApi, setKey, setKeyPrompt, UNREACHABLE } from "./api";
import { json, memoryStorage } from "./test-helpers";

beforeEach(() => vi.stubGlobal("localStorage", memoryStorage()));
afterEach(() => {
  vi.unstubAllGlobals();
  setKeyPrompt(null);
});

describe("describe", () => {
  const res = { status: 422, statusText: "Unprocessable Content" };
  it("returns the API's sentence", () => {
    expect(describeError({ detail: "give exactly one of input or file_ref" }, res)).toBe(
      "give exactly one of input or file_ref",
    );
  });
  it("joins field errors without the body/query prefix", () => {
    const body = { detail: [{ loc: ["body", "mode"], msg: "Input should be 'full' or 'quick'" }, { msg: "bad" }] };
    expect(describeError(body, res)).toBe("mode: Input should be 'full' or 'quick'; bad");
  });
  it("falls back to the status text", () => {
    expect(describeError(undefined, res)).toBe("Unprocessable Content");
    expect(describeError("", { status: 500, statusText: "" })).toBe("HTTP 500");
  });
});

describe("the stored key", () => {
  it("keeps the key in this browser and forgets it on request", () => {
    expect(getKey()).toBeNull();
    setKey("k-1");
    expect(getKey()).toBe("k-1");
    expect(localStorage.getItem("offer-copilot.api-key")).toBe("k-1");
    setKey(null); // "Remove stored key" in the key dialog
    expect(getKey()).toBeNull();
    expect(localStorage.getItem("offer-copilot.api-key")).toBeNull();
  });
});

describe("authFetch", () => {
  it("sends the stored key", async () => {
    setKey("k-1");
    const base = vi.fn(async (req: Request) => json({ url: req.url }));
    await authFetch(new Request("http://api.test/runs"), base as unknown as typeof fetch);
    expect(base.mock.calls[0]?.[0].headers.get("x-api-key")).toBe("k-1");
  });

  it("asks once for a key on 401, stores it and retries with the same body", async () => {
    const prompt = vi.fn(async (reason: string) => (reason ? "k-2" : null));
    setKeyPrompt(prompt);
    const bodies: string[] = [];
    const base = vi.fn(async (req: Request) => {
      bodies.push(await req.text());
      return req.headers.get("x-api-key") === "k-2" ? json({ ok: 1 }) : json({ detail: "missing API key" }, 401);
    });
    const send = () =>
      authFetch(new Request("http://api.test/runs", { method: "POST", body: '{"input":"x"}' }), base as unknown as typeof fetch);
    const [a, b] = await Promise.all([send(), send()]);
    expect([a.status, b.status]).toEqual([200, 200]);
    expect(prompt).toHaveBeenCalledTimes(1);
    expect(prompt.mock.calls[0]?.[0]).toBe("missing API key");
    expect(getKey()).toBe("k-2");
    expect(new Set(bodies)).toEqual(new Set(['{"input":"x"}']));
  });

  it("returns the 401 when the user cancels", async () => {
    setKeyPrompt(async () => null);
    const base = vi.fn(async () => json({ detail: "invalid API key" }, 401));
    const res = await authFetch(new Request("http://api.test/runs"), base as unknown as typeof fetch);
    expect(res.status).toBe(401);
    expect(base).toHaveBeenCalledTimes(1);
    expect(getKey()).toBeNull();
  });

  it("turns a network failure into a readable error", async () => {
    const base = vi.fn(async () => {
      throw new TypeError("fetch failed");
    });
    await expect(authFetch(new Request("http://api.test/health"), base as unknown as typeof fetch)).rejects.toEqual(
      new ApiError(0, UNREACHABLE),
    );
  });
});

describe("makeApi", () => {
  it("calls typed endpoints and raises ApiError with the API's sentence", async () => {
    const seen: string[] = [];
    const base = vi.fn(async (req: Request) => {
      seen.push(`${req.method} ${new URL(req.url).pathname}${new URL(req.url).search}`);
      if (req.url.endsWith("/runs")) return json({ detail: "give exactly one of input or file_ref" }, 422);
      return json({ run_id: "r1", status: "done" });
    });
    const api = makeApi("http://api.test", base as unknown as typeof fetch);
    await expect(api.run("r1")).resolves.toMatchObject({ run_id: "r1" });
    await expect(api.startRun({ mode: "full" })).rejects.toEqual(new ApiError(422, "give exactly one of input or file_ref"));
    await api.resume("r1", { action: "approve", edits: { recruiter_message: "Hi" } });
    await api.runs(5);
    expect(seen).toEqual(["GET /runs/r1", "POST /runs", "POST /runs/r1/resume", "GET /runs?limit=5"]);
  });

  it("uploads a file as multipart form data", async () => {
    let type = "";
    const base = vi.fn(async (req: Request) => {
      type = req.headers.get("content-type") ?? "";
      const form = await req.formData();
      expect((form.get("file") as File).name).toBe("offer.txt");
      return json({ file_ref: "f1", filename: "offer.txt" }, 201);
    });
    const api = makeApi("http://api.test", base as unknown as typeof fetch);
    await expect(api.uploadOffer(new File(["hello"], "offer.txt"))).resolves.toMatchObject({ file_ref: "f1" });
    expect(type).toMatch(/^multipart\/form-data; boundary=/);
  });
});
