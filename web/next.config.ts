import type { NextConfig } from "next";
import { PHASE_DEVELOPMENT_SERVER } from "next/constants";

// The API's own paths. Page names never equal one of them (ADR 0009), so neither the dev proxy below nor the
// production static mount (FastAPI serves `out/` at `/` after its routers) can shadow the API.
export const API_PREFIXES = [
  "admin",
  "applications",
  "audit",
  "graphql",
  "health",
  "healthz",
  "metrics",
  "models",
  "profile",
  "readyz",
  "runs",
  "uploads",
] as const;

const API_ORIGIN = process.env.API_ORIGIN ?? "http://127.0.0.1:8000";

export default function config(phase: string): NextConfig {
  const common: NextConfig = {
    trailingSlash: true, // every page is <page>/index.html: any static file server finds it
    reactStrictMode: true,
    poweredByHeader: false,
  };
  if (phase === PHASE_DEVELOPMENT_SERVER) {
    // `pnpm dev`: the API runs separately on :8000. Rewrites and the static export are mutually exclusive, so
    // they exist only here. API paths have no trailing slash: keep Next from redirecting `/runs` to `/runs/`.
    return {
      ...common,
      skipTrailingSlashRedirect: true,
      async rewrites() {
        return API_PREFIXES.flatMap((p) => [
          { source: `/${p}`, destination: `${API_ORIGIN}/${p}` },
          { source: `/${p}/:rest*`, destination: `${API_ORIGIN}/${p}/:rest*` },
        ]);
      },
    };
  }
  return { ...common, output: "export", images: { unoptimized: true } };
}
