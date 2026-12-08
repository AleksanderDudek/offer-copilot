import Link from "next/link";
import { usd, when } from "@/lib/format";
import type { RunSummary } from "@/lib/types";
import { RunBadge } from "./StatusBadge";

export function RunsTable({ runs, caption }: { runs: RunSummary[]; caption: string }) {
  if (!runs.length) return <p className="hint">No runs yet.</p>;
  return (
    <div className="table-wrap">
      <table>
        <caption className="visually-hidden">{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Offer</th>
            <th scope="col">Status</th>
            <th scope="col">Mode</th>
            <th scope="col" className="num">
              Score
            </th>
            <th scope="col" className="num">
              Cost
            </th>
            <th scope="col">Started</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.run_id}>
              <td>
                <Link href={`/run/?id=${encodeURIComponent(r.run_id)}`}>
                  <b>{r.title || r.input || r.file_ref || r.run_id}</b>
                </Link>
                {r.company ? <div className="hint">{r.company}</div> : null}
              </td>
              <td>
                <RunBadge status={r.status} />
              </td>
              <td>{r.mode === "quick" ? "Quick check" : "Full"}</td>
              <td className="num">{r.match_score ?? "–"}</td>
              <td className="num">{usd(r.cost_usd)}</td>
              <td className="hint">{when(r.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
