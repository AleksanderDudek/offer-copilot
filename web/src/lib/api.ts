// Typed API client. Paths, parameters and request bodies come from the app's OpenAPI document
// (src/api/schema.d.ts, `pnpm gen:api`); response shapes of the plain-object endpoints from ./types.
import createClient from "openapi-fetch";
import type { components, paths } from "@/api/schema";
import type {
  Application,
  ApplicationStatus,
  Estimate,
  Health,
  MetricsSummary,
  ModelsView,
  ProfileDocuments,
  RebuildProgress,
  RunDetail,
  RunSummary,
  Upload,
} from "./types";

export type RunRequest = components["schemas"]["RunRequest"];
export type EstimateRequest = components["schemas"]["EstimateRequest"];
export type ResumeRequest = components["schemas"]["ResumeRequest"];

/** A failed call: `detail` is the API's own sentence (shown to the user as is), `status` 0 = no answer. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {
    super(detail);
    this.name = "ApiError";
  }
}

export const UNREACHABLE = "The API is not reachable: is the server running?";

// ---- API key (AC8): kept in this browser only, sent as X-API-Key -----------------------------------------------

const KEY_STORAGE = "offer-copilot.api-key";

export function getKey(): string | null {
  try {
    return globalThis.localStorage?.getItem(KEY_STORAGE) || null;
  } catch {
    return null; // storage blocked (private mode, sandboxed frame)
  }
}

export function setKey(key: string | null): void {
  try {
    if (key) globalThis.localStorage?.setItem(KEY_STORAGE, key);
    else globalThis.localStorage?.removeItem(KEY_STORAGE);
  } catch {
    /* storage blocked: the key lives for this request only */
  }
}

/** Asks the user for a key (the key dialog registers itself); resolves to null when they cancel. */
export type KeyPrompt = (reason: string) => Promise<string | null>;
let keyPrompt: KeyPrompt | null = null;
let pendingPrompt: Promise<string | null> | null = null;

export function setKeyPrompt(prompt: KeyPrompt | null): void {
  keyPrompt = prompt;
}

function withKey(request: Request): Request {
  const key = getKey();
  if (key) request.headers.set("X-API-Key", key);
  return request;
}

/** `fetch` with the stored key; a 401 asks for a key once (concurrent calls share one dialog) and retries. */
export async function authFetch(request: Request, base: typeof fetch = (r) => fetch(r)): Promise<Response> {
  const spare = request.clone(); // a body can be read once: keep a copy for the retry
  const res = await send(base, withKey(request));
  if (res.status !== 401 || !keyPrompt) return res;
  const reason = describe(await readBody(res.clone()), res);
  pendingPrompt ??= keyPrompt(reason).finally(() => {
    pendingPrompt = null;
  });
  const key = await pendingPrompt;
  if (!key) return res;
  setKey(key);
  return send(base, withKey(spare));
}

async function send(base: typeof fetch, request: Request): Promise<Response> {
  try {
    return await base(request);
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new ApiError(0, UNREACHABLE);
  }
}

// ---- errors --------------------------------------------------------------------------------------------------

async function readBody(res: Response): Promise<unknown> {
  const text = await res.text().catch(() => "");
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

type FieldError = { loc?: (string | number)[]; msg?: string };

/** The API's sentence: `{"detail": "..."}`, or the field errors of a 422, or the status text. */
export function describe(body: unknown, res: Pick<Response, "status" | "statusText">): string {
  const detail = typeof body === "object" && body !== null ? (body as { detail?: unknown }).detail : body;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length) {
    return (detail as FieldError[])
      .map((e) => {
        const field = (e.loc ?? []).filter((p) => p !== "body" && p !== "query").join(".");
        return field ? `${field}: ${e.msg ?? "invalid"}` : (e.msg ?? "invalid");
      })
      .join("; ");
  }
  return res.statusText || `HTTP ${res.status}`;
}

type Result = { data?: unknown; error?: unknown; response: Response };

export async function call<T>(pending: Promise<Result>): Promise<T> {
  const { data, error, response } = await pending;
  if (!response.ok) throw new ApiError(response.status, describe(error, response));
  return data as T;
}

// ---- endpoints -----------------------------------------------------------------------------------------------

export function makeApi(baseUrl = "", base?: typeof fetch) {
  const c = createClient<paths>({ baseUrl, fetch: (request) => authFetch(request, base) });
  const run = (run_id: string) => ({ params: { path: { run_id } } });
  const form = (file: File) => {
    const body = new FormData();
    body.append("file", file);
    return body;
  };
  return {
    health: () => call<Health>(c.GET("/health")),
    models: (profile?: string) => call<ModelsView>(c.GET("/models", { params: { query: { profile } } })),

    estimate: (body: EstimateRequest) => call<Estimate>(c.POST("/runs/estimate", { body })),
    startRun: (body: RunRequest) => call<{ run_id: string }>(c.POST("/runs", { body })),
    runs: (limit = 60) => call<RunSummary[]>(c.GET("/runs", { params: { query: { limit } } })),
    run: (id: string) => call<RunDetail>(c.GET("/runs/{run_id}", run(id))),
    resume: (id: string, body: ResumeRequest) =>
      call<{ run_id: string }>(c.POST("/runs/{run_id}/resume", { ...run(id), body })),
    retry: (id: string) => call<{ run_id: string }>(c.POST("/runs/{run_id}/retry", run(id))),
    deleteRun: (id: string) => call<null>(c.DELETE("/runs/{run_id}", run(id))),
    cv: (id: string) => call<string>(c.GET("/runs/{run_id}/cv.md", { ...run(id), parseAs: "text" })),
    uploadOffer: (file: File) =>
      call<Upload>(c.POST("/uploads", { body: form(file) as never, bodySerializer: (b: unknown) => b })),

    applications: (status?: ApplicationStatus) =>
      call<Application[]>(c.GET("/applications", { params: { query: { status } } })),
    setStatus: (id: string, status: ApplicationStatus, note?: string) =>
      call<Application>(
        c.PATCH("/applications/{application_id}", {
          params: { path: { application_id: id } },
          body: { status, note: note ?? "" },
        }),
      ),

    documents: () => call<ProfileDocuments>(c.GET("/profile/documents")),
    addDocument: (file: File, replace = false) =>
      call<{ document: string; rebuild: RebuildProgress }>(
        c.POST("/profile/documents", {
          params: { query: { replace } },
          body: form(file) as never,
          bodySerializer: (b: unknown) => b,
        }),
      ),
    deleteDocument: (doc_id: string) =>
      call<{ rebuild: RebuildProgress }>(c.DELETE("/profile/documents/{doc_id}", { params: { path: { doc_id } } })),
    deleteProfile: () => call<{ rebuild: RebuildProgress }>(c.DELETE("/profile")),
    rebuild: () => call<RebuildProgress>(c.GET("/profile/rebuild")),

    metrics: (days = 30) => call<MetricsSummary>(c.GET("/metrics/summary", { params: { query: { days } } })),
  };
}

export type Api = ReturnType<typeof makeApi>;
export const api: Api = makeApi();
