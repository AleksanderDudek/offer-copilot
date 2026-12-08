"""Run manager: drives graph runs in the background and turns them into an event stream.

* Each run is a LangGraph thread (``thread_id = run_id``) checkpointed in Postgres, so an approval can be
  resumed after a restart.
* Events (node/tool/LLM/approval/done/error) get a per-run sequence number, are kept in memory for live
  subscribers and persisted to ``run_events`` so the stream can be replayed later (``?after=<seq>``).
* A stream ends when the run comes to rest (awaiting approval, done, error); the client opens a new one
  after resuming. Spend is capped per run (``MAX_COST_PER_RUN_USD``), across resumes.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from langgraph.types import Command
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field, field_validator, model_validator

from agentkit.llm import BudgetExceededError, budget_scope, summarize_usage
from agentkit.llm.capabilities import has_credentials
from agentkit.llm.config import ConfigError, get_models_config, split_model_id
from agentkit.llm.registry import resolve_profile
from agentkit.llm.usage import RunBudget
from agentkit.tracing import bind_emitter, current_otel_ids, trace_scope, trace_url
from agentkit.tracing.langfuse import LangfuseScores
from app.audit import AuditEntry, record, record_on
from app.config import Settings
from app.graph.state import GraphContext
from app.mcp_client import ToolGateway
from app.retention import delete_run
from app.services.errors import ConflictError, InvalidInputError, NotFoundError
from app.services.model_choice import check_model_choice
from app.services.uploads import UploadService

log = logging.getLogger(__name__)

REST_EVENTS = frozenset({"awaiting_triage", "awaiting_approval", "done", "error"})
# Live-only events: no seq, not stored, not replayed (a client that connects later gets the finished result).
EPHEMERAL_EVENTS = frozenset({"draft_delta"})
RunStatus = Literal["running", "awaiting_triage", "awaiting_approval", "done", "rejected", "stopped", "error"]
# Which resume actions fit which pause (quick check: triage; every run: approval).
PAUSE_ACTIONS = {"awaiting_triage": ("draft", "stop"), "awaiting_approval": ("approve", "reject", "revise")}


class RunOptions(BaseModel):
    retrieval_mode: Literal["graph", "hybrid"] = "graph"
    research: bool = True
    auto_approve: bool | None = None


class RunRequest(BaseModel):
    input: str | None = Field(
        default=None, min_length=1, max_length=60_000, description="Offer URL or offer text."
    )
    file_ref: str | None = Field(
        default=None, max_length=64, description="An uploaded offer file (POST /uploads)."
    )
    mode: Literal["full", "quick"] = Field(
        default="full",
        description="quick: analysis + match, then pause (`awaiting_triage`) for `draft` or `stop`; full: everything",
    )
    model_profile: str | None = None
    model_overrides: dict[str, str] = Field(default_factory=dict)
    options: RunOptions = Field(default_factory=RunOptions)

    @model_validator(mode="after")
    def _one_input(self) -> RunRequest:
        if (self.input is None) == (self.file_ref is None):
            raise ValueError("send exactly one of input (URL or offer text) or file_ref (POST /uploads)")
        return self


class ResumeRequest(BaseModel):
    approved: bool | None = None
    action: Literal["approve", "reject", "revise", "draft", "stop"] | None = None
    edits: dict[str, str] = Field(default_factory=dict)
    feedback: str | None = Field(default=None, max_length=4000)

    @field_validator("edits")
    @classmethod
    def _known_fields(cls, v: dict[str, str]) -> dict[str, str]:
        unknown = set(v) - {"cv_markdown", "recruiter_message"}
        if unknown:
            raise ValueError(f"unknown edit fields: {sorted(unknown)}")
        return v

    def payload(self) -> dict[str, Any]:
        action = self.action or ("approve" if self.approved else "reject")
        return {"action": action, "edits": self.edits, "feedback": self.feedback}


class RunConflictError(ConflictError):
    pass


class RunNotFoundError(NotFoundError):
    def __init__(self, run_id: str) -> None:
        super().__init__("run not found")
        self.run_id = run_id


@dataclass
class _Live:
    events: list[dict[str, Any]] = field(default_factory=list)
    subscribers: set[asyncio.Queue[dict[str, Any]]] = field(default_factory=set)
    task: asyncio.Task[None] | None = None
    seq: int = 0


class RunManager:
    def __init__(
        self,
        pool: AsyncConnectionPool[Any],
        graph: Any,
        tools: ToolGateway,
        settings: Settings,
        uploads: UploadService | None = None,
    ) -> None:
        self.pool = pool
        self.graph = graph
        self.tools = tools
        self.settings = settings
        self.uploads = uploads
        self._live: dict[str, _Live] = {}
        self._writes: set[asyncio.Task[None]] = set()
        self._background: set[asyncio.Task[Any]] = set()  # best-effort side effects (Langfuse scores)
        self.scores = LangfuseScores.from_config()

    # ---- lifecycle ---------------------------------------------------------------------------

    async def recover(self) -> int:
        """Runs that were mid-flight when the process stopped cannot continue by themselves."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """UPDATE runs SET status = 'error', updated_at = now(),
                     error = 'The server restarted during this run. Use Retry to continue from the last completed step.'
                   WHERE status = 'running' RETURNING id"""
            )
            return len(await cur.fetchall())

    async def shutdown(self) -> None:
        tasks = [lv.task for lv in self._live.values() if lv.task and not lv.task.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, *self._writes, *self._background, return_exceptions=True)

    # ---- commands ----------------------------------------------------------------------------

    RUN_TASKS = ("supervisor", "offer_extraction", "matching", "writing", "review")

    def validate_models(self, profile: str | None, overrides: dict[str, str]) -> None:
        cfg = get_models_config()
        active = check_model_choice(profile, overrides)
        # A task whose primary model and every fallback lack credentials would fail mid-run: refuse up front.
        tasks = cfg.effective_tasks(active, overrides)
        for name in self.RUN_TASKS:
            candidates = tasks[name].candidates
            if candidates and not any(has_credentials(cfg, m) for m in candidates):
                keys = [cfg.providers[split_model_id(m)[0]].api_key_env for m in candidates]
                missing = ", ".join(sorted({k for k in keys if k}))
                raise ConfigError(
                    f"task {name!r} has no usable model: {missing} not set. Add the key to .env, "
                    "or pick a profile/override that uses a provider you have (e.g. model_profile 'local')."
                )

    async def _offer_upload(self, file_ref: str) -> str:
        """The file name of an uploaded offer, or a 422 naming what to do."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT filename, purpose FROM uploads WHERE id = %s", (file_ref,))
            row = await cur.fetchone()
        if row is None:
            raise InvalidInputError(f"unknown file_ref {file_ref!r}: upload the offer first (POST /uploads)")
        if row["purpose"] != "offer":
            raise InvalidInputError(f"file_ref {file_ref!r} is a {row['purpose']} document, not an offer")
        return str(row["filename"])

    async def create(self, req: RunRequest) -> str:
        self.validate_models(req.model_profile, req.model_overrides)
        if req.file_ref is not None:
            display, kind = await self._offer_upload(req.file_ref), "file"
        else:
            assert req.input is not None
            display = req.input
            kind = "url" if req.input.strip().startswith(("http://", "https://")) else "text"
        run_id = uuid.uuid4().hex[:16]
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                """INSERT INTO runs (id, input, status, mode, model_profile, model_overrides, options, file_ref)
                   VALUES (%s, %s, 'running', %s, %s, %s, %s, %s)""",
                (
                    run_id,
                    display,  # a file run shows its file name in lists
                    req.mode,
                    req.model_profile,
                    Jsonb(req.model_overrides),
                    Jsonb(req.options.model_dump()),
                    req.file_ref,
                ),
            )
            await record(
                conn,
                AuditEntry(
                    actor="user",
                    action="run.created",
                    entity="run",
                    entity_id=run_id,
                    run_id=run_id,
                    details={
                        "input_kind": kind,
                        "mode": req.mode,
                        "model_profile": req.model_profile,
                        "overridden_tasks": sorted(req.model_overrides),
                    },
                ),
            )
        state = {
            "run_id": run_id,
            "input": req.input or "",
            "file_ref": req.file_ref,
            "mode": req.mode,
            "model_overrides": req.model_overrides,
            "model_profile": req.model_profile,
            "options": req.options.model_dump(exclude_none=True),
            "review_rounds": 0,
            "human_revisions": 0,
        }
        self._start(run_id, state, spent=0.0)
        return run_id

    async def _await_idle(self, run_id: str) -> None:
        """A run that just announced its outcome may still be flushing: wait instead of refusing."""
        live = self._live.get(run_id)
        if live and live.task and not live.task.done():
            try:
                await asyncio.wait_for(asyncio.shield(live.task), timeout=15)
            except TimeoutError as exc:
                raise RunConflictError("the run is still executing") from exc

    async def _restart(self, run_id: str, graph_input: Any, row: dict[str, Any]) -> None:
        # Claim the run only if nobody changed it since it was read (another resume, a delete, another replica).
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE runs SET status = 'running', error = NULL, updated_at = now() WHERE id = %s AND status = %s",
                (run_id, row["status"]),
            )
        if cur.rowcount != 1:
            raise RunConflictError(
                "the run changed meanwhile (resumed, retried or deleted elsewhere): reload it"
            )
        try:
            self._start(run_id, graph_input, spent=float(row["cost_usd"]))
        except Exception:
            await self._set(run_id, status=row["status"], error=row["error"])
            raise

    async def resume(self, run_id: str, req: ResumeRequest) -> None:
        await self._await_idle(run_id)
        row = await self.get_row(run_id)
        allowed = PAUSE_ACTIONS.get(row["status"])
        if allowed is None:
            raise RunConflictError(f"run is {row['status']}, not waiting for a decision")
        payload = req.payload()
        if payload["action"] not in allowed:
            what = "triage" if row["status"] == "awaiting_triage" else "approval"
            raise RunConflictError(
                f"the run is waiting for {what}: send action {' or '.join(allowed)} (not {payload['action']})"
            )
        await self._restart(run_id, Command(resume=payload), row)
        await record_on(
            self.pool,
            AuditEntry(
                actor="user",
                action="run.decision",
                entity="run",
                entity_id=run_id,
                run_id=run_id,
                details={
                    "action": payload["action"],
                    "edited_fields": sorted(req.edits),
                    "feedback_chars": len(req.feedback or ""),
                },
            ),
        )
        self._score_decision(run_id, row.get("trace_id"), payload["action"], bool(req.edits))

    async def delete(self, run_id: str) -> None:
        """Delete a run that is not executing: row, events, checkpoints, and its offer file unless another run
        uses it. One content-free ``run.deleted`` audit row remains."""
        executing = RunConflictError("the run is executing: wait until it pauses or ends, then delete it")
        row = await self.get_row(run_id)
        live = self._live.get(run_id)
        if live and live.task and not live.task.done():
            if row["status"] == "running":
                raise executing
            await self._await_idle(run_id)  # paused or ended, still flushing its last events
        if not await delete_run(self.pool, self.graph.checkpointer, run_id):  # refuses a running run
            await self.get_row(run_id)  # gone meanwhile: 404
            raise executing
        self._live.pop(run_id, None)
        if row.get("file_ref") and self.uploads is not None:
            await self.uploads.delete_if_unused(row["file_ref"], reason="request")

    def _score_decision(self, run_id: str, trace_id: str | None, action: str, edited: bool) -> None:
        """Human feedback as Langfuse scores on the trace that produced the draft (data for later tuning)."""
        if self.scores is None or trace_id is None:
            return
        scores = self.scores

        async def send() -> None:
            await scores.score("human_decision", action, data_type="CATEGORICAL", trace_id=trace_id)
            if action in ("approve", "reject"):
                await scores.score(
                    "approved",
                    1 if action == "approve" else 0,
                    data_type="BOOLEAN",
                    trace_id=trace_id,
                    comment="approved with edits" if edited else None,
                )

        task = asyncio.create_task(send(), name=f"score-{run_id}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def retry(self, run_id: str) -> None:
        """Continue a failed run from its last checkpoint (re-runs the step that failed)."""
        await self._await_idle(run_id)
        row = await self.get_row(run_id)
        if row["status"] != "error":
            raise RunConflictError(f"run is {row['status']}; only failed runs can be retried")
        snapshot = await self.graph.aget_state(self._config(run_id))
        if not snapshot.next:
            raise RunConflictError(
                "nothing to retry: the run finished (e.g. rejected input); start a new run"
            )
        await self._restart(run_id, None, row)
        await record_on(
            self.pool,
            AuditEntry(
                actor="user",
                action="run.retried",
                entity="run",
                entity_id=run_id,
                run_id=run_id,
                details={"from_step": ",".join(snapshot.next)},
            ),
        )

    # ---- driving -----------------------------------------------------------------------------

    def _config(self, run_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": run_id}, "recursion_limit": self.settings.graph_recursion_limit}

    def _start(self, run_id: str, graph_input: Any, spent: float) -> None:
        live = self._live.setdefault(run_id, _Live())
        if live.task and not live.task.done():
            raise RunConflictError("run is already executing")
        live.task = asyncio.create_task(self._drive(run_id, graph_input, spent), name=f"run-{run_id}")

    async def _drive(self, run_id: str, graph_input: Any, spent: float) -> None:
        config = self._config(run_id)
        ctx = GraphContext(
            tools=self.tools,
            max_human_revisions=self.settings.max_human_revisions,
            matching_batch_size=self.settings.matching_batch_size,
        )
        status: RunStatus = "error"
        error: str | None = None
        terminal: tuple[str, dict[str, Any]] | None = None
        budget: RunBudget | None = None
        kind = (
            "run"
            if isinstance(graph_input, dict)
            else "run.resume"
            if graph_input is not None
            else "run.retry"
        )
        row = await self.get_row(run_id)
        profile = resolve_profile(row["model_profile"])
        with (
            bind_emitter(lambda t, d: self.emit(run_id, t, d), run_id),
            trace_scope(
                kind,
                session_id=run_id,  # every resume/retry is its own trace; the session groups them
                tags=[kind, f"profile:{profile}", f"mode:{row.get('mode') or 'full'}"],
                metadata={"run_id": run_id, "model_profile": profile},
            ) as root,
        ):
            if ids := current_otel_ids():
                await self._set(run_id, trace_id=ids[0])
            await self._sync_seq(run_id)
            try:
                with budget_scope(self.settings.max_cost_per_run_usd, spent) as budget:
                    async for _ in self.graph.astream(
                        graph_input, config, context=ctx, stream_mode="updates"
                    ):
                        pass
                snapshot = await self.graph.aget_state(config)
                values = snapshot.values
                if snapshot.interrupts:
                    pause = snapshot.interrupts[0].value
                    triage = isinstance(pause, dict) and pause.get("type") == "triage"
                    status = "awaiting_triage" if triage else "awaiting_approval"
                    terminal = (status, pause)
                elif values.get("error"):
                    error = values["error"]
                    terminal = ("error", {"message": error, "recoverable": False})
                else:
                    stopped = values.get("decision") == "stop"
                    status = "done" if values.get("approved") else "stopped" if stopped else "rejected"
                    terminal = (
                        "done",
                        {
                            "approved": bool(values.get("approved")),
                            "stopped": stopped,
                            "application_id": values.get("application_id"),
                            "cost": summarize_usage(values.get("usage", []))["total"],
                        },
                    )
            except BudgetExceededError as exc:
                error = str(exc)
                terminal = ("error", {"message": error, "recoverable": False})
            except asyncio.CancelledError:
                error = "The server stopped during this run. Use Retry to continue."
                raise
            except Exception as exc:
                log.exception("run failed")
                error = f"{type(exc).__name__}: {exc}"[:1000]
                terminal = ("error", {"message": error, "recoverable": True})
            finally:
                root.set_attribute("run.status", status)
                # Persist the outcome before announcing it: a client reacting to the event reads fresh state.
                # Spend comes from the budget, not from state: a node that failed paid but returned no usage.
                await self._finish(run_id, status, error, spent_usd=budget.spent_usd if budget else spent)
                if terminal:
                    self.emit(run_id, *terminal)
                    await asyncio.gather(*self._writes, return_exceptions=True)
                self._evict(run_id)

    def _evict(self, run_id: str) -> None:
        """Drop in-memory events of a run at rest with no listeners (the database keeps the full log)."""
        live = self._live.get(run_id)
        if live is None or live.subscribers:
            return
        if live.task is None or live.task.done() or live.task is asyncio.current_task():
            self._live.pop(run_id, None)

    async def _finish(
        self, run_id: str, status: RunStatus, error: str | None, spent_usd: float = 0.0
    ) -> None:
        try:
            snapshot = await self.graph.aget_state(self._config(run_id))
            values = snapshot.values
        except Exception:
            values = {}
        offer, match = values.get("offer"), values.get("match")
        cost = max(summarize_usage(values.get("usage", []))["total"]["cost_usd"], spent_usd)
        await self._set(
            run_id,
            status=status,
            error=error,
            title=offer.title if offer else None,
            company=offer.company if offer else None,
            match_score=match.overall_score if match else None,
            cost_usd=cost,
        )
        await asyncio.gather(*self._writes, return_exceptions=True)

    # ---- events ------------------------------------------------------------------------------

    async def _sync_seq(self, run_id: str) -> None:
        live = self._live.setdefault(run_id, _Live())
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT coalesce(max(seq), 0) AS s FROM run_events WHERE run_id = %s", (run_id,)
            )
            row = await cur.fetchone()
        live.seq = max(live.seq, int(row["s"]) if row else 0)

    def emit(self, run_id: str, event_type: str, data: dict[str, Any]) -> None:
        live = self._live.setdefault(run_id, _Live())
        if event_type in EPHEMERAL_EVENTS:
            ts = datetime.now(UTC).isoformat(timespec="milliseconds")
            # ``after``: the stored event it follows; a subscriber still replaying older events drops it
            for q in list(live.subscribers):
                q.put_nowait({"seq": None, "after": live.seq, "type": event_type, "ts": ts, "data": data})
            return
        live.seq += 1
        event = {
            "seq": live.seq,
            "type": event_type,
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "data": data,
        }
        live.events.append(event)
        for q in list(live.subscribers):
            q.put_nowait(event)
        task = asyncio.get_running_loop().create_task(self._persist(run_id, event))
        self._writes.add(task)
        task.add_done_callback(self._writes.discard)

    async def _persist(self, run_id: str, event: dict[str, Any]) -> None:
        try:
            async with self.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO run_events (run_id, seq, type, data) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (run_id, event["seq"], event["type"], Jsonb(event["data"])),
                )
        except Exception:
            log.exception("could not persist event")

    async def events(self, run_id: str, after: int = 0) -> AsyncIterator[dict[str, Any]]:
        """Replay events after ``after``, then follow live ones until the run comes to rest."""
        row = await self.get_row(run_id)
        live = self._live.setdefault(run_id, _Live())
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        live.subscribers.add(queue)
        try:
            async with self.pool.connection() as conn:
                cur = await conn.execute(
                    "SELECT seq, type, data, ts FROM run_events WHERE run_id = %s AND seq > %s ORDER BY seq",
                    (run_id, after),
                )
                stored = [
                    {
                        "seq": r["seq"],
                        "type": r["type"],
                        "data": r["data"],
                        "ts": r["ts"].isoformat(timespec="milliseconds"),
                    }
                    for r in await cur.fetchall()
                ]
            seen = after
            history = {e["seq"]: e for e in stored} | {e["seq"]: e for e in live.events if e["seq"] > after}
            last_type = None
            for seq in sorted(history):
                yield history[seq]
                seen, last_type = seq, history[seq]["type"]
            running = live.task is not None and not live.task.done()
            if not running and (row["status"] != "running" or last_type in REST_EVENTS):
                return
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield {"type": "ping"}
                    continue
                if event["seq"] is None:  # ephemeral: passed through, the replay cursor stays put
                    if event.get("after", 0) >= seen:  # not overtaken by a stored event already sent
                        yield event
                    continue
                if event["seq"] <= seen:
                    continue
                seen = event["seq"]
                yield event
                if event["type"] in REST_EVENTS:
                    return
        finally:
            live.subscribers.discard(queue)
            self._evict(run_id)

    # ---- queries -----------------------------------------------------------------------------

    async def get_row(self, run_id: str) -> dict[str, Any]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM runs WHERE id = %s", (run_id,))
            row = await cur.fetchone()
        if row is None:
            raise RunNotFoundError(run_id)
        return dict(row)

    _COLUMNS = frozenset(
        {"status", "error", "title", "company", "match_score", "cost_usd", "mode", "trace_id"}
    )

    async def _set(self, run_id: str, **fields: Any) -> None:
        unknown = set(fields) - self._COLUMNS
        if unknown:  # column names are code, never input - keep it that way
            raise ValueError(f"not a runs column: {sorted(unknown)}")
        cols = ", ".join(f"{k} = %({k})s" for k in fields)
        async with self.pool.connection() as conn:
            await conn.execute(
                f"UPDATE runs SET {cols}, updated_at = now() WHERE id = %(id)s", {**fields, "id": run_id}
            )

    async def get(self, run_id: str) -> dict[str, Any]:
        row = await self.get_row(run_id)
        snapshot = await self.graph.aget_state(self._config(run_id))
        v = snapshot.values or {}

        def dump(x: Any) -> Any:
            return x.model_dump(mode="json") if hasattr(x, "model_dump") else x

        return {
            "run_id": run_id,
            "status": row["status"],
            "error": row["error"],
            "created_at": row["created_at"].isoformat(),
            "updated_at": row["updated_at"].isoformat(),
            "input": row["input"],
            "file_ref": row.get("file_ref"),
            "mode": row.get("mode", "full"),
            "model_profile": row["model_profile"],
            "model_overrides": row["model_overrides"],
            "options": row["options"],
            "trace_id": row.get("trace_id"),
            "trace_url": trace_url(row.get("trace_id")),
            "next": list(snapshot.next),
            "awaiting": snapshot.interrupts[0].value if snapshot.interrupts else None,
            "offer": dump(v.get("offer")),
            "match": dump(v.get("match")),
            "evidence": [dump(e) for e in v.get("evidence", [])],
            "draft": dump(v.get("draft")),
            "review": dump(v.get("review")),
            "review_rounds": v.get("review_rounds", 0),
            "human_revisions": v.get("human_revisions", 0),
            "decision": v.get("decision"),
            "approved": v.get("approved"),
            "application_id": v.get("application_id"),
            "usage": summarize_usage(v.get("usage", [])),
            "trail": [str(m.content) for m in v.get("messages", [])],
        }

    _SUMMARY = """SELECT id AS run_id, status, mode, title, company, match_score, cost_usd, error, created_at,
                         left(input, 140) AS input, file_ref
                  FROM runs"""

    async def list(self, limit: int = 30) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(f"{self._SUMMARY} ORDER BY created_at DESC LIMIT %s", (limit,))
            rows = await cur.fetchall()
        return [{**r, "created_at": r["created_at"].isoformat()} for r in rows]

    async def summaries(self, run_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """List rows (as ``list`` returns them) for these runs, in one query; missing runs are left out."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(f"{self._SUMMARY} WHERE id = ANY(%s)", ([*run_ids],))
            rows = await cur.fetchall()
        return {r["run_id"]: {**r, "created_at": r["created_at"].isoformat()} for r in rows}
