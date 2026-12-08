"""Per-chunk entity/relation extraction.

* ``LLMExtractor`` - task ``kg_extraction`` with structured output; the result is augmented with every
  taxonomy skill the chunk mentions (deterministic, so no skill the model overlooked goes missing).
* ``RuleExtractor`` - no LLM: reads the markdown conventions of the profile (``**Stack:**``,
  ``**Company:**``, ``Project:`` headings, achievement bullets) plus taxonomy mentions. Lets the whole
  system run without an API key, and is the baseline the LLM extractor is compared with.

Both return an ``ExtractionResult`` whose provenance is the chunk it came from.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from langchain_core.messages import HumanMessage, SystemMessage

from agentkit.llm.structured import get_structured
from agentkit.prompts import load_prompt
from app.guardrails.pii import pii_scope
from app.models.schemas import UsageRecord
from kg.schema import ExtractedEntity, ExtractedRelation, ExtractionResult
from kg.taxonomy import Taxonomy


@dataclass
class ChunkInput:
    chunk_id: str
    heading: str
    text: str
    doc_type: str = "note"
    doc_title: str = ""


@dataclass
class ExtractOutput:
    result: ExtractionResult
    usage: list[UsageRecord] = field(default_factory=list)


class Extractor(Protocol):
    name: str

    async def extract(self, chunk: ChunkInput) -> ExtractOutput: ...


def _add_mentions(result: ExtractionResult, chunk: ChunkInput, taxonomy: Taxonomy) -> ExtractionResult:
    known = {e.name.casefold() for e in result.entities} | {
        (taxonomy.canonical(e.name) or "").casefold() for e in result.entities
    }
    for canonical in taxonomy.find_mentions(f"{chunk.heading}\n{chunk.text}"):
        if canonical.casefold() not in known:
            result.entities.append(ExtractedEntity(name=canonical, type="Technology", description=""))
            known.add(canonical.casefold())
    return result


class LLMExtractor:
    name = "llm"

    def __init__(self, taxonomy: Taxonomy, profile: str | None = None) -> None:
        self.taxonomy = taxonomy
        self.profile = profile

    async def extract(self, chunk: ChunkInput) -> ExtractOutput:
        def messages(provider: str) -> list[Any]:
            return [
                SystemMessage(content=load_prompt("kg_extraction", provider)),
                HumanMessage(
                    content=f'<profile_fragment document="{chunk.doc_title}" section="{chunk.heading}">\n'
                    f"{chunk.text}\n</profile_fragment>"
                ),
            ]

        with pii_scope():  # the profile is personal data; a node gets this from `traced`
            res = await get_structured("kg_extraction", ExtractionResult, profile=self.profile).ainvoke(
                messages
            )
        return ExtractOutput(result=_add_mentions(res.value, chunk, self.taxonomy), usage=res.usage)


# --------------------------------------------------------------------------------------------
# Rule-based extractor
# --------------------------------------------------------------------------------------------

_FIELD = re.compile(r"^\s*[-*]\s*\*\*(?P<key>[^*:]+):?\*\*:?\s*(?P<value>.+?)\s*$")
_BULLET = re.compile(r"^\s*[-*]\s+(?P<text>.+?)\s*$")
_EXPERIENCE = re.compile(r"^(?P<company>[^—–-]+?)\s+[—–-]\s+(?P<role>.+?)(?:\s*\(.*\))?$")
_PAREN = re.compile(r"\s*\([^)]*\)\s*$")


def _clean_name(name: str) -> str:
    return _PAREN.sub("", name).strip().strip("*").strip()


class RuleExtractor:
    name = "rules"

    def __init__(self, taxonomy: Taxonomy) -> None:
        self.taxonomy = taxonomy

    async def extract(self, chunk: ChunkInput) -> ExtractOutput:
        return ExtractOutput(result=self.extract_sync(chunk))

    def extract_sync(self, chunk: ChunkInput) -> ExtractionResult:
        ents: dict[tuple[str, str], ExtractedEntity] = {}
        rels: list[ExtractedRelation] = []

        def ent(name: str, type_: str, description: str = "") -> str:
            key = (type_, name.casefold())
            if key not in ents:
                ents[key] = ExtractedEntity(name=name, type=type_, description=description)
            elif description and not ents[key].description:
                ents[key].description = description
            return name

        def rel(src: str, dst: str, type_: str) -> None:
            if src.casefold() != dst.casefold():
                rels.append(ExtractedRelation(source=src, target=dst, type=type_))

        last = chunk.heading.split(" > ")[-1] if chunk.heading else ""
        project: str | None = None
        container: str | None = None  # Role at a company, from CV experience headings
        if last.lower().startswith("project:"):
            project = ent(_clean_name(last.split(":", 1)[1]), "Project")
            container = project
        elif chunk.doc_type == "cv" and (m := _EXPERIENCE.match(last)):
            company = ent(_clean_name(m.group("company")), "Company")
            role = ent(_clean_name(m.group("role")), "Role")
            rel(role, company, "WORKED_AT")
            container = role

        fields: dict[str, str] = {}
        in_achievements = False
        description_lines: list[str] = []
        for line in chunk.text.splitlines():
            if m := _FIELD.match(line):
                fields[m.group("key").strip().lower()] = m.group("value").strip()
                continue
            stripped = line.strip()
            if stripped.lower().strip("*").strip(":") == "achievements":
                in_achievements = True
                continue
            if project and in_achievements and (b := _BULLET.match(line)):
                text = b.group("text")
                ach = ent(text if len(text) <= 140 else text[:137] + "…", "Achievement", text)
                rel(ach, project, "PART_OF")
                for skill in self.taxonomy.find_mentions(text):
                    rel(ach, ent(skill, "Technology"), "DEMONSTRATES")
                continue
            if stripped:
                description_lines.append(stripped)

        if project:
            if desc := " ".join(description_lines)[:300]:
                ents[("Project", project.casefold())].description = desc
            employer = fields.get("company", "")
            employer = "" if employer.lower() == "personal" else _clean_name(employer)
            if employer:
                rel(project, ent(employer, "Company"), "PART_OF")
            if role_field := fields.get("role"):
                role_name = ent(_clean_name(role_field), "Role")
                rel(project, role_name, "HAD_ROLE")
                if employer:
                    rel(role_name, employer, "WORKED_AT")
            if domain_field := fields.get("domain"):
                rel(project, ent(_clean_name(domain_field), "Domain"), "PART_OF")
            for item in re.split(r",|;", fields.get("stack", "")):
                if item.strip():
                    name = self.taxonomy.canonical(item.strip()) or item.strip()
                    rel(ent(name, "Technology"), project, "USED_IN")

        # Every taxonomy skill mentioned anywhere in the chunk is an entity grounded in this chunk;
        # inside a project or a role it was also used there.
        for line in chunk.text.splitlines():
            for skill in self.taxonomy.find_mentions(line):
                desc = line.strip(" -*") if chunk.doc_type == "skills" else ""
                ent(skill, "Technology", desc[:200])
                if container and not (project and in_achievements and _BULLET.match(line)):
                    rel(skill, container, "USED_IN")
        for skill in self.taxonomy.find_mentions(chunk.heading):
            ent(skill, "Technology")

        return ExtractionResult(entities=list(ents.values()), relations=_dedupe(rels))


def _dedupe(rels: list[ExtractedRelation]) -> list[ExtractedRelation]:
    seen: set[tuple[str, str, str]] = set()
    out: list[ExtractedRelation] = []
    for r in rels:
        key = (r.source.casefold(), r.target.casefold(), r.type)
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out
