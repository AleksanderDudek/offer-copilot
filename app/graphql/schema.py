"""The GraphQL schema (specs/010): queries, mutations and a subscription over the same services as REST.

Resolvers validate with the REST request models and call ``RunManager`` / ``ApplicationService``, so rules, audit
rows and error sentences cannot drift between the two APIs."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from typing import Any

import strawberry
from graphql import GraphQLError
from graphql.validation import NoSchemaIntrospectionCustomRule
from pydantic import TypeAdapter
from strawberry.extensions import (
    AddValidationRules,
    MaskErrors,
    MaxAliasesLimiter,
    MaxTokensLimiter,
    QueryDepthLimiter,
    SchemaExtension,
)
from strawberry.types import ExecutionContext

from app.graphql.context import (
    ApiError,
    GqlInfo,
    for_write,
    principal_of,
    service_errors,
    should_mask,
)
from app.graphql.types import (
    Application,
    DraftEdits,
    Run,
    RunEvent,
    RunSummary,
    StartedRun,
    StartRunInput,
)
from app.models.schemas import ApplicationStatus
from app.services.applications import StatusUpdate
from app.services.errors import InvalidInputError, NotFoundError
from app.services.runs import ResumeRequest, RunRequest

MAX_DEPTH, MAX_ALIASES, MAX_TOKENS = 10, 15, 2000
MAX_RUNS = 200  # as GET /runs
_STATUS = TypeAdapter(ApplicationStatus)


def _set(**values: Any) -> dict[str, Any]:
    """Arguments the caller gave (``None`` = not given), so the request models apply their own defaults."""
    return {k: v for k, v in values.items() if v is not None}


@strawberry.type
class Query:
    @strawberry.field(
        description="A run with everything REST `GET /runs/{id}` returns; null if there is none."
    )
    async def run(self, info: GqlInfo, id: strawberry.ID) -> Run | None:
        principal_of(info)
        with service_errors():
            d = await info.context.loaders.run_detail.load(str(id))
        return Run.of(d) if d else None

    @strawberry.field(description="Recent runs, newest first (as `GET /runs`); `detail` loads in one batch.")
    async def runs(self, info: GqlInfo, limit: int = 30) -> list[RunSummary]:
        principal_of(info)
        with service_errors():
            if not 1 <= limit <= MAX_RUNS:
                raise InvalidInputError(f"limit must be between 1 and {MAX_RUNS}")
            rows = await info.context.runs.list(limit)
        return [RunSummary.of(r) for r in rows]

    @strawberry.field(description="Tracker entries, optionally with one status (draft, sent, interview …).")
    async def applications(
        self, info: GqlInfo, status: str | None = None, limit: int = 200
    ) -> list[Application]:
        principal_of(info)
        with service_errors():
            if not 1 <= limit <= 500:
                raise InvalidInputError("limit must be between 1 and 500")
            wanted = _STATUS.validate_python(status) if status is not None else None
            rows = await info.context.applications.list(wanted, limit)
        return [Application.of(r) for r in rows]

    @strawberry.field(description="One tracker entry; null if there is none.")
    async def application(self, info: GqlInfo, id: strawberry.ID) -> Application | None:
        principal_of(info)
        with service_errors():
            try:
                row = await info.context.applications.get(str(id))
            except NotFoundError:
                return None
        return Application.of(row)


@strawberry.type
class Mutation:
    # Results are nullable: when one mutation of a request fails, the others' results are still returned.

    @strawberry.mutation(
        description="Start a run, as `POST /runs`. Follow it with the `runEvents` subscription."
    )
    async def start_run(self, info: GqlInfo, input: StartRunInput) -> StartedRun | None:
        ctx = await for_write(info)
        with service_errors():
            req = RunRequest.model_validate(
                _set(
                    input=input.input,
                    file_ref=input.file_ref,
                    mode=input.mode,
                    model_profile=input.model_profile,
                    model_overrides=input.model_overrides,
                    options=input.options,
                )
            )
            run_id = await ctx.runs.create(req)
        return StartedRun(run_id=strawberry.ID(run_id), status="running")

    @strawberry.mutation(
        description="Decide on a paused run, as `POST /runs/{id}/resume`: `draft`/`stop` at triage, "
        "`approve`/`reject`/`revise` at approval."
    )
    async def resume_run(
        self,
        info: GqlInfo,
        id: strawberry.ID,
        action: str,
        edits: DraftEdits | None = None,
        feedback: str | None = None,
    ) -> StartedRun | None:
        ctx = await for_write(info)
        with service_errors():
            req = ResumeRequest.model_validate(
                _set(
                    action=action,
                    edits=_set(cv_markdown=edits.cv_markdown, recruiter_message=edits.recruiter_message)
                    if edits
                    else None,
                    feedback=feedback,
                )
            )
            await ctx.runs.resume(str(id), req)
        return StartedRun(run_id=id, status="running")

    @strawberry.mutation(description="Move a tracker entry to another status, as `PATCH /applications/{id}`.")
    async def update_application_status(
        self, info: GqlInfo, id: strawberry.ID, status: str, note: str = ""
    ) -> Application | None:
        ctx = await for_write(info)
        with service_errors():
            body = StatusUpdate.model_validate({"status": status, "note": note})
            row = await ctx.applications.update_status(str(id), body.status, body.note)
        return Application.of(row)


@strawberry.type
class Subscription:
    @strawberry.subscription(
        description="A run's events, as the SSE stream: stored events after `after`, then live ones (`draft_delta` "
        "has `seq: null`); completes when the run comes to rest."
    )
    async def run_events(
        self, info: GqlInfo, id: strawberry.ID, after: int = 0
    ) -> AsyncGenerator[RunEvent, None]:
        principal_of(info)
        runs = info.context.runs
        with service_errors():
            await runs.get_row(str(id))  # NOT_FOUND before the stream starts
        async for event in runs.events(str(id), max(after, 0)):
            if event["type"] == "ping":
                continue
            yield RunEvent(seq=event["seq"], type=event["type"], ts=event["ts"], data=event["data"])


class Schema(strawberry.Schema):
    def process_errors(
        self, errors: list[GraphQLError], execution_context: ExecutionContext | None = None
    ) -> None:
        """Log only unexpected failures: caller mistakes and service errors are answers, not incidents."""
        unexpected = [e for e in errors if should_mask(e)]
        if unexpected:
            super().process_errors(unexpected, execution_context)


def build_schema(introspection: bool = True, max_depth: int = MAX_DEPTH) -> Schema:
    """The deepest query the schema allows today is 7 levels (applications → run → detail → match → requirements →
    path → nodes, depth 6 as the limiter counts); the depth limit guards what later fields add."""
    # factories: Strawberry builds fresh extensions for every operation
    extensions: list[Callable[[], SchemaExtension]] = [
        lambda: QueryDepthLimiter(max_depth=max_depth),
        lambda: MaxAliasesLimiter(max_alias_count=MAX_ALIASES),
        lambda: MaxTokensLimiter(max_token_count=MAX_TOKENS),
        lambda: MaskErrors(should_mask_error=should_mask),
    ]
    if not introspection:
        extensions.append(lambda: AddValidationRules([NoSchemaIntrospectionCustomRule]))
    return Schema(query=Query, mutation=Mutation, subscription=Subscription, extensions=extensions)


__all__ = ["ApiError", "Schema", "build_schema"]
