import json

import pytest
from pydantic import BaseModel

from app.models.schemas import (
    Draft,
    GraphPath,
    MatchAssessment,
    OfferSpec,
    Requirement,
    RequirementMatch,
    ReviewAssessment,
    SupervisorDecision,
    compute_overall_score,
    count_words,
)

UNSAFE_KEYWORDS = {
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "pattern",
    "minItems",
    "maxItems",
}


def _walk(node: object) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        found |= set(node) & UNSAFE_KEYWORDS
        for v in node.values():
            found |= _walk(v)
    elif isinstance(node, list):
        for v in node:
            found |= _walk(v)
    return found


@pytest.mark.parametrize("schema", [OfferSpec, MatchAssessment, ReviewAssessment, SupervisorDecision])
def test_llm_facing_schemas_avoid_unsupported_keywords(schema: type[BaseModel]) -> None:
    assert _walk(schema.model_json_schema()) == set()


def test_scores_are_clamped_by_validators() -> None:
    m = MatchAssessment.model_validate(
        {
            "requirements": [{"requirement": "Python", "status": "direct", "score": 140, "rationale": "x"}],
            "summary": "s",
        }
    )
    assert m.requirements[0].score == 100
    assert ReviewAssessment(grounding_score=-2).grounding_score == 0.0


def test_all_requirements_dedupes_by_canonical() -> None:
    offer = OfferSpec(
        title="Dev",
        required_skills=[Requirement(name="k8s", canonical="Kubernetes"), Requirement(name="Python")],
        nice_to_have=[Requirement(name="Kubernetes", canonical="Kubernetes"), Requirement(name="Go")],
    )
    keys = [(r.key, nice) for r, nice in offer.all_requirements()]
    assert keys == [("Kubernetes", False), ("Python", False), ("Go", True)]


def test_graph_path_render() -> None:
    p = GraphPath(nodes=["LangGraph", "LangChain", "Offer Copilot"], relations=["SUBSKILL_OF", "USED_IN"])
    assert p.render() == "LangGraph —SUBSKILL_OF→ LangChain —USED_IN→ Offer Copilot"


def test_overall_score_caps_by_status_and_weights_nice_to_have() -> None:
    reqs = [
        RequirementMatch(requirement="Python", status="direct", score=90, rationale=""),
        RequirementMatch(requirement="LangGraph", status="transferable", score=95, rationale=""),
        RequirementMatch(requirement="Rust", status="missing", score=40, rationale=""),
        RequirementMatch(requirement="Go", status="missing", score=0, rationale="", nice_to_have=True),
    ]
    # (90 + 60 + 0 + 0.3*0) / 3.3
    assert compute_overall_score(reqs) == round(150 / 3.3)
    assert compute_overall_score([]) == 0


def test_draft_word_count_and_json() -> None:
    d = Draft(cv_markdown="# CV", recruiter_message="Dzień dobry, piszę w sprawie oferty — AI/ML.")
    assert d.message_words == count_words(d.recruiter_message) == 7
    assert json.loads(d.model_dump_json())["message_words"] == 7


def test_graph_path_render_reverse_edges() -> None:
    p = GraphPath(nodes=["Python", "Support Copilot", "Cut AHT by 32%"], relations=["USED_IN", "<-PART_OF"])
    assert p.render() == "Python —USED_IN→ Support Copilot ←PART_OF— Cut AHT by 32%"
