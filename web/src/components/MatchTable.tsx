// AC4: every requirement with its status (icon + text + colour), score, reason, the evidence it cites (document,
// heading, text) and, for a transferable match, the path through the knowledge graph.
import type { Evidence, GraphPath, MatchReport } from "@/lib/types";
import { MatchBadge } from "./StatusBadge";

export function renderPath(p: GraphPath): string {
  let out = p.nodes[0] ?? "";
  p.relations.forEach((rel, i) => {
    const next = p.nodes[i + 1] ?? "?";
    out += rel.startsWith("<-") ? ` ←${rel.slice(2)}— ${next}` : ` —${rel}→ ${next}`;
  });
  return out;
}

export function MatchTable({ match, evidence }: { match: MatchReport; evidence: Evidence[] }) {
  const byId = new Map(evidence.map((e) => [e.chunk_id, e]));
  return (
    <section className="card" aria-labelledby="match-title">
      <div className="card-head">
        <div>
          <p className="kicker">The match</p>
          <h2 id="match-title">How your profile fits</h2>
        </div>
        <div className="score" aria-label={`Overall score ${match.overall_score} of 100`}>
          <span className="score-num">{match.overall_score}</span>
          <span className="score-of">/ 100</span>
        </div>
      </div>
      <p>{match.summary}</p>
      <div className="row" style={{ marginBottom: "0.8rem" }}>
        <MatchCount n={match.counts.direct} status="direct" />
        <MatchCount n={match.counts.transferable} status="transferable" />
        <MatchCount n={match.counts.missing} status="missing" />
        <span className="chip">{match.retrieval_mode === "graph" ? "GraphRAG" : "Hybrid search"}</span>
      </div>
      <div className="grid-2" style={{ gridTemplateColumns: "1fr 1fr", marginBottom: "1rem" }}>
        <div>
          <h3>Strengths</h3>
          <List items={match.strengths} />
        </div>
        <div>
          <h3>Gaps</h3>
          <List items={match.gaps} />
        </div>
      </div>
      <h3>Requirements</h3>
      <ul className="reqs">
        {match.requirements.map((r) => {
          const quotes = r.evidence_chunk_ids.map((id) => byId.get(id)).filter((e): e is Evidence => Boolean(e));
          return (
            <li key={r.requirement} className="req">
              <div>
                <span className="req-name">{r.requirement}</span>
                {r.nice_to_have ? <span className="hint"> · nice to have</span> : null}
                {r.level !== "unspecified" ? <span className="hint"> · {r.level}</span> : null}
              </div>
              <div className="row">
                <MatchBadge status={r.status} />
                <span className="mono" aria-label={`score ${r.score} of 100`}>
                  {r.score}
                </span>
                <span className="bar" aria-hidden="true">
                  <i style={{ width: `${Math.max(0, Math.min(100, r.score))}%` }} />
                </span>
              </div>
              <p className="req-why">{r.rationale}</p>
              {r.graph_path && r.status === "transferable" ? (
                <p className="req-path">
                  <span className="visually-hidden">Graph path: </span>
                  {renderPath(r.graph_path)}
                </p>
              ) : null}
              <details>
                <summary>
                  Evidence ({quotes.length}){" "}
                  <span className="visually-hidden">for {r.requirement}</span>
                </summary>
                {quotes.length ? (
                  quotes.map((e) => (
                    <blockquote key={e.chunk_id} className="evidence">
                      <cite>{[e.doc_title, e.heading?.replaceAll(" > ", " › ")].filter(Boolean).join(" — ")}</cite>
                      <span style={{ whiteSpace: "pre-wrap" }}>{e.text.slice(0, 900)}</span>
                    </blockquote>
                  ))
                ) : (
                  <p className="hint">No evidence cited.</p>
                )}
              </details>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function MatchCount({ n, status }: { n: number; status: "direct" | "transferable" | "missing" }) {
  return (
    <span className="row" style={{ gap: "0.3rem" }}>
      <MatchBadge status={status} /> <span className="mono">{n}</span>
    </span>
  );
}

function List({ items }: { items: string[] }) {
  return items.length ? (
    <ul>
      {items.map((s, i) => (
        <li key={i}>{s}</li>
      ))}
    </ul>
  ) : (
    <p className="hint">—</p>
  );
}
