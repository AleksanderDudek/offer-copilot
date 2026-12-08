"use client";

// AC7: the profile documents everything is matched against: upload (replace on demand), delete one or all (after
// a confirmation), and the re-index that follows.
import { useState } from "react";
import { Banner } from "@/components/Banner";
import { api } from "@/lib/api";
import { errorText, when } from "@/lib/format";
import { useInterval, useLoad } from "@/lib/hooks";

export default function ProfilePage() {
  const docs = useLoad("docs", api.documents);
  const [file, setFile] = useState<File | null>(null);
  const [replace, setReplace] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [confirming, setConfirming] = useState<string | null>(null);
  const rebuild = docs.data?.rebuild;
  useInterval(docs.reload, 2000, rebuild?.status === "running");

  async function act(work: () => Promise<unknown>, done: string) {
    setBusy(true);
    setError(null);
    try {
      await work();
      setMessage(done);
      setConfirming(null);
      docs.reload();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="reveal">
      <header className="page-head">
        <div>
          <p className="kicker">Profile</p>
          <h1>What the copilot knows about you</h1>
          <p className="lede">
            Your CV and notes. Every match cites them and every sentence of a draft comes from them — nothing else.
          </p>
        </div>
      </header>
      <p className="visually-hidden" aria-live="polite">
        {message}
      </p>
      {error ? (
        <Banner tone="bad" title="That did not work:">
          {error}
        </Banner>
      ) : null}
      {docs.data?.demo ? (
        <Banner tone="info" title="The demo profile is in use.">
          Upload your own CV below: the demo documents are then set aside.
        </Banner>
      ) : null}
      {rebuild && rebuild.status !== "idle" ? (
        <Banner
          tone={rebuild.status === "error" ? "bad" : rebuild.status === "done" ? "ok" : "info"}
          title={
            rebuild.status === "running"
              ? `Re-indexing${rebuild.stage ? ` (${rebuild.stage})` : ""}…`
              : rebuild.status === "done"
                ? "Index up to date."
                : "Re-index failed:"
          }
        >
          {rebuild.status === "error" ? rebuild.error : null}
        </Banner>
      ) : null}

      <div className="grid-2">
        <section className="card" aria-labelledby="docs-title">
          <div className="card-head">
            <h2 id="docs-title">Documents</h2>
            <span className="hint">{docs.data?.folder}</span>
          </div>
          {docs.error ? (
            <p className="field-error" role="alert">
              {docs.error}
            </p>
          ) : !docs.data?.documents.length ? (
            <p className="hint">No documents yet.</p>
          ) : (
            <ul className="reqs">
              {docs.data.documents.map((d) => (
                <li key={d.id} className="req">
                  <div>
                    <span className="req-name">{d.title || d.path}</span>
                    <div className="hint">
                      {d.doc_type ?? "document"} · {d.chunks} passages · {when(d.updated_at)}
                    </div>
                  </div>
                  {docs.data?.demo ? null : confirming === d.id ? (
                    <div className="row">
                      <button
                        type="button"
                        className="btn danger small"
                        disabled={busy}
                        onClick={() => act(() => api.deleteDocument(d.id), `${d.path} deleted.`)}
                      >
                        Delete {d.path}
                      </button>
                      <button type="button" className="btn ghost small" onClick={() => setConfirming(null)}>
                        Keep
                      </button>
                    </div>
                  ) : (
                    <button type="button" className="btn small" onClick={() => setConfirming(d.id)}>
                      Delete…
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>

        <div>
          <form
            className="card stack"
            aria-labelledby="upload-title"
            onSubmit={(e) => {
              e.preventDefault();
              if (file) void act(() => api.addDocument(file, replace), `${file.name} uploaded; re-indexing.`);
            }}
          >
            <h2 id="upload-title">Add a document</h2>
            <div>
              <label htmlFor="doc-file">CV, project notes or a cover letter</label>
              <input
                id="doc-file"
                type="file"
                accept=".pdf,.docx,.md,.txt"
                onChange={(e) => setFile(e.target.files?.[0] ?? null)}
              />
            </div>
            <label className="row" style={{ fontWeight: 400 }}>
              <input type="checkbox" checked={replace} onChange={(e) => setReplace(e.target.checked)} /> Replace a
              document with the same name
            </label>
            <div className="row">
              <button type="submit" className="btn primary" disabled={!file || busy}>
                Upload
              </button>
            </div>
          </form>

          {!docs.data?.demo && docs.data?.documents.length ? (
            <section className="card stack" aria-labelledby="erase-title">
              <h2 id="erase-title">Delete the whole profile</h2>
              <p className="muted">
                Every document and everything derived from it: passages, embeddings and the knowledge graph. The demo
                profile is used afterwards.
              </p>
              {confirming === "*" ? (
                <div className="row">
                  <button
                    type="button"
                    className="btn danger"
                    disabled={busy}
                    onClick={() => act(api.deleteProfile, "Profile deleted.")}
                  >
                    Yes, delete everything
                  </button>
                  <button type="button" className="btn ghost" onClick={() => setConfirming(null)}>
                    Keep my profile
                  </button>
                </div>
              ) : (
                <div>
                  <button type="button" className="btn danger" onClick={() => setConfirming("*")}>
                    Delete my profile…
                  </button>
                </div>
              )}
            </section>
          ) : null}
        </div>
      </div>
    </div>
  );
}
