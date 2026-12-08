"use client";

// AC7: the applications you approved, and where each one stands.
import Link from "next/link";
import { useState } from "react";
import { ApplicationBadge } from "@/components/StatusBadge";
import { api } from "@/lib/api";
import { errorText, safeHref, when } from "@/lib/format";
import { useLoad } from "@/lib/hooks";
import { APPLICATION_STATUSES, type ApplicationStatus } from "@/lib/types";

export default function TrackerPage() {
  const [filter, setFilter] = useState<ApplicationStatus | "">("");
  const apps = useLoad(`apps:${filter}`, () => api.applications(filter || undefined));
  const [message, setMessage] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function move(id: string, title: string, status: ApplicationStatus) {
    setError(null);
    try {
      await api.setStatus(id, status);
      setMessage(`“${title}” marked as ${status}.`);
      apps.reload();
    } catch (err) {
      setError(errorText(err));
    }
  }

  return (
    <div className="reveal">
      <header className="page-head">
        <div>
          <p className="kicker">Tracker</p>
          <h1>Your applications</h1>
          <p className="lede">Approved applications land here. Move each one along as you hear back.</p>
        </div>
        <div>
          <label htmlFor="filter">Show</label>
          <select id="filter" value={filter} onChange={(e) => setFilter(e.target.value as ApplicationStatus | "")}>
            <option value="">All statuses</option>
            {APPLICATION_STATUSES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </div>
      </header>
      <p className="visually-hidden" aria-live="polite">
        {message}
      </p>
      {error ? (
        <p className="field-error" role="alert">
          {error}
        </p>
      ) : null}
      <section className="card">
        {apps.error ? (
          <p className="field-error" role="alert">
            {apps.error}
          </p>
        ) : apps.loading ? (
          <p className="hint">Loading…</p>
        ) : !apps.data?.length ? (
          <div className="empty">
            <h2>Nothing here yet</h2>
            <p>
              Approve a draft on a <Link href="/">new run</Link> and it appears here.
            </p>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <caption className="visually-hidden">Applications</caption>
              <thead>
                <tr>
                  <th scope="col">Offer</th>
                  <th scope="col" className="num">
                    Score
                  </th>
                  <th scope="col">Status</th>
                  <th scope="col">Change to</th>
                  <th scope="col">Updated</th>
                </tr>
              </thead>
              <tbody>
                {apps.data.map((a) => {
                  const url = safeHref(a.offer_url);
                  return (
                    <tr key={a.id}>
                      <td>
                        <b>{a.title}</b>
                        <div className="hint">
                          {a.company ?? ""}
                          {url ? (
                            <>
                              {a.company ? " · " : ""}
                              <a href={url} target="_blank" rel="noopener noreferrer nofollow">
                                offer<span className="visually-hidden"> (opens in a new tab)</span> ↗
                              </a>
                            </>
                          ) : null}
                          {a.run_id ? (
                            <>
                              {" · "}
                              <Link href={`/run/?id=${encodeURIComponent(a.run_id)}`}>run</Link>
                            </>
                          ) : null}
                        </div>
                      </td>
                      <td className="num">{a.match_score ?? "–"}</td>
                      <td>
                        <ApplicationBadge status={a.status} />
                      </td>
                      <td>
                        <label className="visually-hidden" htmlFor={`status-${a.id}`}>
                          Status of {a.title}
                        </label>
                        <select
                          id={`status-${a.id}`}
                          value={a.status}
                          onChange={(e) => void move(a.id, a.title, e.target.value as ApplicationStatus)}
                        >
                          {APPLICATION_STATUSES.map((s) => (
                            <option key={s} value={s}>
                              {s}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td className="hint">{when(a.updated_at)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
