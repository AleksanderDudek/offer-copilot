"""Knowledge-graph extraction schemas and the allowed (source type, relation, target type) combinations."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.models.schemas import EntityType, RelationType

SKILL_TYPES: frozenset[str] = frozenset({"Skill", "Technology"})
ANY: frozenset[str] = frozenset(
    {"Skill", "Technology", "Project", "Achievement", "Role", "Company", "Domain"}
)

# relation -> (allowed source types, allowed target types)
RELATION_RULES: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "USED_IN": (SKILL_TYPES, frozenset({"Project", "Role"})),
    "DEMONSTRATES": (frozenset({"Achievement", "Project"}), SKILL_TYPES),
    "PART_OF": (frozenset({"Achievement", "Project", "Role"}), frozenset({"Project", "Company", "Domain"})),
    "WORKED_AT": (frozenset({"Role", "Project"}), frozenset({"Company"})),
    "HAD_ROLE": (frozenset({"Project", "Company"}), frozenset({"Role"})),
    "RELATED_TO": (ANY, ANY),
    "SUBSKILL_OF": (SKILL_TYPES, SKILL_TYPES),
}


def relation_allowed(rel: str, src_type: str, dst_type: str) -> bool:
    rule = RELATION_RULES.get(rel)
    return bool(rule and src_type in rule[0] and dst_type in rule[1])


class ExtractedEntity(BaseModel):
    name: str = Field(description="Short name as written in the text, e.g. 'LangChain', 'Support Copilot'.")
    type: EntityType
    description: str = Field(
        default="", description="One sentence from the text's perspective; may be empty."
    )


class ExtractedRelation(BaseModel):
    source: str = Field(description="Name of the source entity (must be in `entities`).")
    target: str = Field(description="Name of the target entity (must be in `entities`).")
    type: RelationType


class ExtractionResult(BaseModel):
    entities: list[ExtractedEntity] = Field(default_factory=list)
    relations: list[ExtractedRelation] = Field(default_factory=list)


class ResolutionDecision(BaseModel):
    """LLM-facing: are two names the same real-world entity?"""

    same: bool
    canonical_name: str = Field(description="Preferred name if same, else the first name.")
    reason: str = Field(description="One short sentence.")
