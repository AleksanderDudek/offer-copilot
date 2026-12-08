import type { ReactNode } from "react";

type Tone = "ok" | "warn" | "bad" | "info";

/** A message with what to do next. Errors are announced at once (role=alert), the rest politely. */
export function Banner({ tone, title, children, actions }: { tone: Tone; title?: string; children?: ReactNode; actions?: ReactNode }) {
  return (
    <div className={`banner tone-${tone}`} role={tone === "bad" ? "alert" : "status"}>
      <div className="banner-text">
        {title ? <b>{title} </b> : null}
        {children}
      </div>
      {actions ? <div className="row">{actions}</div> : null}
    </div>
  );
}
