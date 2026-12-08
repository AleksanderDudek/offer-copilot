import { safeHref } from "@/lib/format";
import type { Offer } from "@/lib/types";

export function OfferCard({ offer }: { offer: Offer }) {
  const salaries = offer.salaries.map(
    (s) =>
      `${s.min ?? "?"}–${s.max ?? "?"} ${s.currency ?? ""}${s.period ? `/${s.period}` : ""}${s.contract ? ` ${s.contract}` : ""}`,
  );
  const facts = [
    offer.work_mode !== "unspecified" ? offer.work_mode : null,
    offer.seniority,
    ...offer.contract_types,
    ...salaries,
    `offer in ${offer.language === "pl" ? "Polish" : "English"}`,
  ].filter(Boolean) as string[];
  const source = safeHref(offer.source_url);
  return (
    <section className="card" aria-labelledby="offer-title">
      <p className="kicker">The offer</p>
      <h2 id="offer-title">{offer.title}</h2>
      <p className="muted">
        {[offer.company, offer.location].filter(Boolean).join(" · ")}
        {source ? (
          <>
            {" · "}
            <a href={source} target="_blank" rel="noopener noreferrer nofollow">
              source<span className="visually-hidden"> (opens in a new tab)</span> ↗
            </a>
          </>
        ) : null}
      </p>
      <div>
        {facts.map((f, i) => (
          <span key={i} className="chip">
            {f}
          </span>
        ))}
      </div>
    </section>
  );
}
