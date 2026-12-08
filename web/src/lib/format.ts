import { ApiError } from "./api";

export const usd = (x: number | null | undefined, digits = 4): string =>
  x == null || !Number.isFinite(x) ? "–" : `$${x.toFixed(digits)}`;

export const seconds = (ms: number): string => `${(ms / 1000).toFixed(1)} s`;

/** ISO 8601 time as local date and time; also the compact stamps of eval result files (`20261208T164156Z`). */
export function when(iso: string | null | undefined): string {
  if (!iso) return "–";
  const compact = iso.match(/^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$/);
  const d = new Date(compact ? `${compact.slice(1, 4).join("-")}T${compact.slice(4, 7).join(":")}Z` : iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** An evaluation figure: counts as integers, scores with three decimals. */
export const figure = (x: number): string => (Number.isInteger(x) ? String(x) : x.toFixed(3));

/** The sentence to show for a failed call: the API's own, never a stack trace. */
export function errorText(err: unknown): string {
  if (err instanceof ApiError) return err.detail;
  if (err instanceof Error && err.name === "AbortError") return "Cancelled.";
  return "Something went wrong. Try again.";
}

/** Only http(s) links leave the app (offer text and model output are untrusted). */
export const safeHref = (url: string | null | undefined): string | undefined =>
  url && /^https?:\/\//i.test(url) ? url : undefined;

export const pct = (x: number | null | undefined): string => (x == null ? "–" : `${Math.round(x * 100)}%`);
