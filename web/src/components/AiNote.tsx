// specs/013 AC6 (AI Act Article 50 in spirit, see docs/governance/ai-act-assessment.md): wherever a draft is shown,
// say that a model wrote it, which models the run used, and that the candidate is its author. The model ids are
// rendered as text, never as HTML.

export function AiNote({ models }: { models: string[] }) {
  return (
    <div className="banner tone-info ai-note" role="note" aria-label="About this draft">
      <div className="banner-text">
        <b>Drafted by a model</b>
        {models.length ? <> ({models.join(", ")})</> : null} from the evidence in your profile. You are the
        author: check every line before you send it.
      </div>
    </div>
  );
}
