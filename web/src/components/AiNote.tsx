// specs/013 AC6 (AI Act Article 50 in spirit, see docs/governance/ai-act-assessment.md): wherever a draft is shown,
// say that a model wrote it, which models the run used, and that the candidate is its author. While the draft streams
// the run is not over, so no list is shown: it would leave out the models still to be called. The model ids are
// rendered as text, never as HTML.

export function AiNote({ models = [], streaming = false }: { models?: string[]; streaming?: boolean }) {
  return (
    <div className="banner tone-info ai-note" role="note" aria-label="About this draft">
      <div className="banner-text">
        <b>{streaming ? "A model is drafting this" : "Drafted by a model"}</b> from the evidence in your profile.
        {!streaming && models.length ? <> Models in this run: {models.join(", ")}.</> : null} You are the author:
        check every line before you send it.
      </div>
    </div>
  );
}
