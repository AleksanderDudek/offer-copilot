# AI Act assessment

**Verified on:** 2026-12-08

How the EU AI Act (Regulation (EU) 2024/1689, as amended by the Digital Omnibus on AI, Regulation (EU) 2026/1744)
applies to Offer Copilot. This is the project's own reasoning with its sources, written so that a compliance officer
can check it; it is not legal advice. The law and its dates were checked against the sources below on the date
above. Re-verify before a release that changes who uses the tool or what it does with its output, and whenever the
Official Journal publishes an act amending Regulation 2024/1689 (the owner is named in risk R11 of the
[risk register](risk-register.md)): read the consolidated text on EUR-Lex, then this page's Classification and
Transparency sections against it, and update the date.

## In short
- **Not prohibited and not high-risk.** The system helps one candidate prepare their own application. Annex III
  point 4(a) covers systems *intended to be used for the recruitment or selection* of people; nothing here recruits
  or selects anyone, compares candidates or reaches an employer's decision.
- **A candidate using it for their own job search** is, in our reading, a natural person in a purely personal,
  non-professional activity: Article 2(10) lifts the deployer's obligations from them.
- **Transparency (Article 50)** applies from 2 August 2026. The page tells the candidate that a model drafted the
  CV and the message and which models did (AC6 of spec 013). Machine-readable marking of the exported text
  (Article 50(2)) is not built: it would be needed if the project were placed on the market (see below).
- **If a recruiter or an agency used it to rank or filter people**, it would become a high-risk system under
  Annex III point 4(a), with obligations from 2 December 2027. That use is out of scope and not supported (R12,
  ADR 0017).

## Dates that apply
As amended by Regulation (EU) 2026/1744 (signed 8 July 2026, published in the Official Journal on 24 July 2026, in
force since 27 July 2026):

| Obligation | Applies from |
|---|---|
| Prohibited practices (Article 5) and AI literacy (Article 4) | 2 February 2025 (the Omnibus added prohibitions and changed Article 4, see below) |
| General-purpose AI models (Chapter V): the model providers' duties | 2 August 2025 |
| Transparency (Article 50) | 2 August 2026, not postponed; for systems placed on the market before that date, the marking in Article 50(2) from 2 December 2026 |
| Regulatory sandboxes in each member state | 2 August 2027 |
| High-risk systems in Annex III (including 4(a), recruitment) | 2 December 2027 (was 2 August 2026) |
| High-risk systems in Annex I (product safety legislation) | 2 August 2028 |

## Roles
- **Provider** (Article 3(3)): whoever develops the system and places it on the market or puts it into service under
  their own name. The maintainer publishes the source code as a portfolio project; that is not a commercial
  activity, so in our reading the project is not *placed on the market* by being published. Free and open-source
  release does not take a system out of Article 50 or Article 5 anyway (Article 2(12)). An organisation that runs
  the system for others under its name becomes its provider.
- **Deployer** (Article 3(4)): whoever uses the system under their authority, except in a personal non-professional
  activity. A candidate on their own job search: Article 2(10) ("This Regulation does not apply to obligations of
  deployers who are natural persons using AI systems in the course of a purely personal non-professional
  activity"). A careers service or an outplacement firm running it for its clients: a deployer, with Article 50(3)
  and (4) and Article 4 to consider.
- **General-purpose model providers** (Anthropic, OpenAI, Google and the open-weight models run locally): their own
  Chapter V duties; this system is downstream of them and uses them through their APIs or local inference.

## Classification
- **Article 5 (prohibited practices): none apply.** No manipulation or exploitation of vulnerabilities, no social
  scoring, no emotion recognition in the workplace, no biometric categorisation, no remote biometric identification;
  the Omnibus's new prohibitions on generating sexual content do not concern a CV writer.
- **High-risk, Annex III point 4: no.** Point 4(a) covers "AI systems intended to be used for the recruitment or
  selection of natural persons, in particular to place targeted job advertisements, to analyse and filter job
  applications, and to evaluate candidates"; point 4(b) covers decisions on work relationships, promotion,
  termination, task allocation and monitoring. Classification follows the *intended purpose* (Article 3(12)): here,
  to help a candidate understand an offer and write their own application. The match score evaluates an offer
  against the candidate's profile for the candidate's own decision, not a candidate for an employer. The system holds
  one profile, cannot compare people, and sends nothing to an employer.
- **Not a safety component** of a product in Annex I.
- **Article 50 (transparency): relevant**, because the system generates text; see Transparency.

## What would change the classification
- **A recruiter, an agency or an employer using it** to analyse, filter, score or rank applicants, or loading
  someone else's CV as "the profile": Annex III point 4(a), high-risk from 2 December 2027, with risk management,
  data governance, logging, human oversight, accuracy, registration and a conformity assessment. Not supported (R12).
- **Several profiles and a comparison between them**, or a ranking of candidates for an offer: the same.
- **Placing it on the market or putting it into service for others** (a hosted service, a paid product): the
  operator becomes the provider; Article 50(2) machine-readable marking of the generated CV and message applies
  unless an exception holds; Article 4 applies to the operator's staff.
- **Sending applications automatically** or talking to recruiters on the candidate's behalf: the recruiter would
  then interact with an AI system (Article 50(1)) and receive generated text without a human author in between.

## Transparency
- **Article 50(1), interacting with an AI system:** the candidate knows they are using an AI tool (the page says so
  at every draft). Recruiters never interact with the system.
- **Article 50(2), marking generated text:** applies to providers of systems generating synthetic text, except where
  the system performs "an assistive function for standard editing" or does "not substantially alter the input data".
  The writer composes a new CV and message from the candidate's evidence, so the exception is doubtful. Today the
  project is not placed on the market (see Roles), so no marking is built; the exported CV is plain Markdown the
  candidate edits and sends as their own, and plain text cannot carry a robust mark. If the project is placed on the
  market, add machine-readable marking to the export and to the API's draft fields (out of scope of spec 013).
- **Article 50(4), text published to inform the public:** a job application is not published and is not on a matter
  of public interest.
- **What the system does anyway:** every draft carries a note that a model wrote it from the candidate's evidence,
  which models the run used, and that the candidate is the author and must check every line, in the web UI
  (`code: web/src/components/AiNote.tsx::AiNote`) and in the bundled UI served when it is not built
  (`test: tests/unit/test_web_serving.py::test_the_bundled_ui_says_a_model_wrote_the_draft`); the
  [model card](model-card.md) says which model does what.

## Other obligations
- **Article 4 (AI literacy):** binds providers and deployers to take measures so that their staff using AI systems
  have sufficient AI literacy; the Omnibus changed this duty (commentary describes it as softened) and its exact
  wording should be read in the consolidated text before relying on it. For a candidate on their own job search,
  Article 2(10) applies. An organisation deploying the tool briefs its users with the model card, the
  [OWASP map](../security/owasp-llm.md) and this page.
- **GDPR** applies independently of the AI Act: the candidate's own data, and the recruiter's contact data inside
  offers. Retention and deletion are in the [data retention statement](data-retention.md); a lawful basis and a
  DPIA are for a deployer that processes other people's data (out of scope of spec 013).
- **The model providers' terms** (data retention, training on inputs) apply to every cloud call; the `local` profile
  keeps everything on the machine.

## Sources
- [Regulation (EU) 2024/1689 (Artificial Intelligence Act), EUR-Lex](https://eur-lex.europa.eu/eli/reg/2024/1689/oj)
- [Regulation (EU) 2026/1744 (Digital Omnibus on AI), EUR-Lex](https://eur-lex.europa.eu/eli/reg/2026/1744/oj)
- [Article 2, Scope (artificialintelligenceact.eu)](https://artificialintelligenceact.eu/article/2/)
- [Article 3, Definitions (artificialintelligenceact.eu)](https://artificialintelligenceact.eu/article/3/)
- [Article 4, AI literacy (artificialintelligenceact.eu)](https://artificialintelligenceact.eu/article/4/)
- [Article 50, Transparency obligations (artificialintelligenceact.eu)](https://artificialintelligenceact.eu/article/50/)
- [Annex III, High-risk AI systems (artificialintelligenceact.eu)](https://artificialintelligenceact.eu/annex/3/)
- [Digital Omnibus on AI: what changes and when (regulation-ai.eu)](https://regulation-ai.eu/en/omnibus)
- [EU AI Omnibus enters into force, amending the AI Act (White & Case)](https://www.whitecase.com/insight-alert/eu-ai-omnibus-enters-force-amending-ai-act)
- [Digital Omnibus on AI has been published (Cuatrecasas)](https://www.cuatrecasas.com/en/global/intellectual-property/art/digital-omnibus-ai-has-been-published)
- [Regulation (EU) 2026/1744 in the EEA-Lex database (EFTA)](https://www.efta.int/eea-lex/32026r1744)
