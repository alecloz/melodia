import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from threading import BoundedSemaphore, Lock
from time import monotonic, time_ns
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel

from backend.app.agents.alice_client import AliceClient
from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import EraRequest, ResearchScope, Role
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.narrative_factchecker import NarrativeFactChecker
from backend.app.agents.factcheck_contract import TECHNICAL
from backend.app.agents.gigachat_client import GigaChatLLM
from backend.app.agents.graph import ACTIVE_ROLES, CheckedClaim, ResearchOrchestrator
from backend.app.agents.llm import LLMClient, ModelCallError
from backend.app.agents.observability import ResearchCancelled, RunControl
from backend.app.agents.runtime import AgentExecution, ROLE_INSTRUCTIONS
from backend.app.agents.verification_constraints import finding_key
from backend.app.api_contracts import (
    AgentName, AgentStatus, ContextCacheMetrics, ContextMaterial,
    ContextMetadata, ContextRecording, ErrorDetails,
    ErrorResponse, FactcheckEntry, PublishedClaim, PublishedNarrative,
    ResearchPart, ResearchResponse, ResearchTarget, ResearchTiming,
    SupportingSource, TokenUsage, TraceEvent,
)
from backend.app.catalog.repository import CatalogRecording, CatalogRepository
from backend.app.catalog.research_sources import ResearchLibrary, publisher_id
from backend.app.research_cache import (
    EPOCH_ROLES, VerifiedRole, load_verified, save_verified,
)
from backend.app.music.factory import filter_recording_playback


logger = logging.getLogger(__name__)

ModelFactory = Callable[[ResearchScope, AgentName], LLMClient]
GeneratorFactory = Callable[[RunControl], LLMClient]
JudgeFactory = Callable[[], LLMClient]
ResearchWorkflow = Literal["direct", "legacy"]
ResearchOutcome = ResearchResponse | ErrorResponse | None
EventSink = Callable[[str, BaseModel], None]

ERRORS = {
    400: ("BAD_REQUEST", "The request could not be processed."),
    404: ("NOT_FOUND", "The requested resource was not found."),
    405: ("METHOD_NOT_ALLOWED", "This method is not allowed."),
    422: (
        "INVALID_REQUEST",
        "Provide a supported country, a year from 1980 to 2020 and the documented fields.",
    ),
    429: (
        "RESEARCH_LIMIT",
        "All research slots are in use. Try again when a run ends.",
    ),
    500: ("INTERNAL_ERROR", "An internal error occurred."),
    503: (
        "MODEL_UNAVAILABLE",
        "The configured model provider is unavailable.",
    ),
}

UNAVAILABLE_CODES = {
    "MODEL_INIT_ERROR",
    "MODEL_INIT_TIMEOUT",
    "MODEL_ERROR",
    "MODEL_TIMEOUT",
}


class DirectEraScope(EraRequest):
    """Внутренний контекст LLM. Публичный API не изменяется."""

    country: str
    artist: str | None = None
    title: str | None = None


def publication_metrics(checks):
    return {
        "formed_claims": len(checks),
        "verified_claims": sum(
            c.publication_status == "verified" for c in checks
        ),
        "source_linked_claims": sum(
            c.publication_status == "source_linked" for c in checks
        ),
        "contradicted_claims": sum(
            c.verdict == "contradicted" for c in checks
        ),
        "insufficient_claims": sum(
            c.verdict == "insufficient" for c in checks
        ),
        "technical_errors": sum(
            c.diagnostic_code in TECHNICAL
            or c.status in {"invalid", "error", "timeout"}
            for c in checks
        ),
    }


def api_error(
    status: int,
    run_id: UUID | None = None,
    *,
    recording: bool = False,
    duplicate: bool = False,
) -> ErrorResponse:

    code, message = ERRORS.get(
        status,
        ("HTTP_ERROR", "The request could not be completed."),
    )

    if recording:
        code = "RECORDING_NOT_FOUND"
        message = "The recording was not found in the selected era."

    if duplicate:
        code = "RESEARCH_IN_PROGRESS"
        message = "This tab still has a research run in progress."

    return ErrorResponse(
        error=ErrorDetails(
            code=code,
            message=message,
            status=status,
            run_id=run_id,
        )
    )


class ResearchStarted(ResearchTarget):
    run_id: UUID


@dataclass
class ResearchJob:
    control: RunControl
    result: asyncio.Future[ResearchOutcome]


class ResearchService:
    def __init__(
        self,
        repository: CatalogRepository,
        model_factory: ModelFactory | None,
        max_concurrent: int,
        *,
        workflow: ResearchWorkflow = "direct",
        generator_factory: GeneratorFactory | None = None,
        judge_factory: JudgeFactory | None = None,
    ):
        if workflow == "direct":
            if model_factory is not None:
                raise ValueError("model_factory requires workflow='legacy'")
        elif workflow == "legacy":
            if model_factory is None or generator_factory is not None or judge_factory is not None:
                raise ValueError("Legacy workflow requires only model_factory")
        else:
            raise ValueError("Unknown research workflow")

        self.repository = repository
        self.workflow = workflow
        self.model_factory = model_factory
        self.generator_factory = generator_factory
        self.judge_factory = judge_factory

        # Внешний поиск отключён.
        self.source_provider = None

        self.slots = BoundedSemaphore(max_concurrent)
        self.active_clients: set[UUID] = set()
        self.active_owners: dict[str, int] = {}
        self.admission_lock = Lock()
        self.cancelled_runs = 0

    def clear_cache(
        self,
        owner: str,
        country_key: str | None = None,
        year: int | None = None,
    ) -> int | None:
        """Clear owner cache only when no owner research is active."""
        with self.admission_lock:
            if self.active_owners.get(owner, 0):
                return None

            return self.repository.clear_verified_research(
                owner, country_key, year,
            )

    def cached(
        self,
        era: EraRequest,
        recording_id: str | None,
        owner: str,
    ) -> ResearchResponse | ErrorResponse:

        recording = (
            self._recording(era, recording_id)
            if recording_id is not None
            else None
        )

        if recording_id is not None and recording is None:
            return api_error(404, recording=True)

        run_id = uuid4()

        target = {
            **era.model_dump(),
            "recording_id": recording_id,
        }

        snapshots = load_verified(
            self.repository,
            owner,
            era,
            recording_id,
            direct=self.workflow == "direct",
        )

        metrics = self._metrics(
            snapshots,
            recording_id,
            (),
            snapshot_only=True,
        )

        trace = self._cache_events(run_id, metrics)

        return self._combine(
            self._empty(target, run_id, trace),
            snapshots,
            metrics,
            recording,
        )

    def _recording(
        self,
        era: ResearchScope,
        recording_id: str,
    ) -> CatalogRecording | None:

        if not isinstance(era, EraRequest):
            return None

        return next(
            (
                item
                for item in self.repository.find_recordings(era)
                if item.recording_id == recording_id
            ),
            None,
        )

    @staticmethod
    def _direct_scope(
        era: ResearchScope,
        recording: CatalogRecording | None,
    ) -> ResearchScope:

        if not isinstance(era, EraRequest):
            return era

        if era.country_key == "RU":
            country = "СССР" if era.year < 1992 else "Россия"
        elif era.country_key == "US":
            country = "США"
        else:
            country = "Великобритания (Англия)"

        return DirectEraScope(
            country_key=era.country_key,
            year=era.year,
            country=country,
            artist=recording.artist if recording else None,
            title=recording.title if recording else None,
        )

    def start(
        self,
        era: ResearchScope,
        send: EventSink | None = None,
        *,
        client_id: UUID | None = None,
        recording_id: str | None = None,
        owner: str | None = None,
        part: ResearchPart = "all",
        force_refresh: bool = False,
    ) -> ResearchJob | ErrorResponse:

        recording = None

        if recording_id is not None:
            recording = self._recording(
                era,
                recording_id,
            )

            if recording is None:
                return api_error(404, recording=True)

        if part == "music" and recording is None:
            return api_error(422)

        run_id = uuid4()
        started = monotonic()
        started_at = time_ns()

        trace: list[TraceEvent] = []
        contexts: list[ContextMetadata] = []

        event_lock = Lock()

        def observe(entry: dict) -> None:
            if control.cancelled.is_set():
                return

            with event_lock:
                event = TraceEvent(
                    run_id=run_id,
                    role=entry["role"],
                    event=entry["event"],
                    status=entry.get("status", "running"),
                    elapsed_ms=entry["elapsed_ms"],
                    run_elapsed_ms=round(
                        (monotonic() - started) * 1000
                    ),
                    call_count=entry.get("call", 0),
                    diagnostic_code=entry.get("reason"),
                    tool=entry.get("tool"),
                    prompt_tokens=entry.get("prompt_tokens"),
                    completion_tokens=entry.get(
                        "completion_tokens"
                    ),
                    total_tokens=entry.get("total_tokens"),
                    finish_reason=entry.get("finish_reason"),
                    provider_stage=entry.get("provider_stage"),
                    provider_request_id=entry.get("provider_request_id"),
                    provider_model=entry.get("provider_model"),
                    provider_http_status=entry.get("provider_http_status"),
                    category_role=entry.get("category_role"),
                    claims=entry.get("claims"),
                    narrative=entry.get("narrative"),
                    research_ms=entry.get("research_ms"),
                    verification_ms=entry.get("verification_ms"),
                    queue_ms=entry.get("queue_ms"),
                    provider_ms=entry.get("provider_ms"),
                )

                trace.append(event)

                context = entry.get("context")

                if context is not None:
                    context = dict(context)

                    if (
                        context.get("generation_messages")
                        or context.get("judge_messages")
                    ):
                        context["source_run_id"] = str(run_id)
                        context["diagnostic_origin"] = "fresh"

                    # В Direct LLM отсутствуют свидетельства,
                    # но существующий контракт инспектора сохраняется.
                    context.setdefault("selected_evidence_ids", [])
                    context.setdefault("selected_recording_ids", [])
                    context.setdefault("excluded", [])
                    context.setdefault("materials", [])

                    music_context = (
                        event.role == "musicologist"
                        or context.get("checked_claim_role")
                        == "musicologist"
                    )

                    scope = (
                        target
                        if music_context
                        else {
                            key: value
                            for key, value in target.items()
                            if key != "recording_id"
                        }
                    )

                    contexts.append(
                        ContextMetadata(
                            **scope,
                            role=event.role,
                            **context,
                        )
                    )

                if send is not None:
                    send(event.event, event)

        control = RunControl(observe)

        def release_slot(
            *,
            cancelled: bool = False,
        ) -> None:

            with self.admission_lock:
                self.cancelled_runs += int(cancelled)

                if client_id is not None:
                    self.active_clients.remove(client_id)

                if owner is not None:
                    remaining = self.active_owners[owner] - 1
                    if remaining:
                        self.active_owners[owner] = remaining
                    else:
                        del self.active_owners[owner]

                self.slots.release()

        def work() -> ResearchOutcome:
            outcome = None

            try:
                control.checkpoint()

                if send is not None:
                    send(
                        "research_started",
                        ResearchStarted(
                            run_id=run_id,
                            **target,
                        ),
                    )

                if owner is not None:
                    outcome = self._reuse(
                        era,
                        target,
                        run_id,
                        control,
                        trace,
                        contexts,
                        started,
                        recording,
                        owner,
                        part,
                        force_refresh,
                        started_at,
                        send,
                    )
                else:
                    roles = self._requested_roles(part)

                    outcome = self._run(
                        era,
                        target,
                        run_id,
                        control,
                        trace,
                        contexts,
                        started,
                        recording,
                        roles,
                    )

            except ResearchCancelled:
                pass

            except Exception:
                logger.error(
                    "Research failed with INTERNAL_ERROR (run_id=%s)",
                    run_id,
                )

                outcome = api_error(500, run_id)

            finally:
                cancelled = (
                    control.cancelled.is_set()
                    or outcome is None
                )

                release_slot(cancelled=cancelled)

            timing = ResearchTiming(
                ttfvr_ms=next(
                    (
                        event.run_elapsed_ms
                        for event in trace
                        if event.event == "category_processed"
                        and (
                            any(
                                c.publication_status == "verified"
                                for c in event.claims or []
                            )
                            or (
                                event.narrative is not None
                                and event.narrative.review_status
                                == "model_reviewed"
                            )
                        )
                    ),
                    None,
                ),
                total_ms=round(
                    (monotonic() - started) * 1000
                ),
                outcome=(
                    "cancelled"
                    if cancelled
                    else outcome.error.code
                    if isinstance(outcome, ErrorResponse)
                    else outcome.status
                ),
            )

            logger.info(
                "Research finished (run_id=%s, outcome=%s, total_ms=%s, ttfvr_ms=%s)",
                run_id,
                timing.outcome,
                timing.total_ms,
                timing.ttfvr_ms,
            )

            if cancelled:
                return None

            updates = {"timing": timing}

            if isinstance(outcome, ResearchResponse):
                updates["elapsed_ms"] = timing.total_ms

            outcome = outcome.model_copy(update=updates)

            if send is not None and not control.cancelled.is_set():
                name = (
                    "error"
                    if isinstance(outcome, ErrorResponse)
                    else "research_finished"
                )

                send(name, outcome)

            return outcome

        with self.admission_lock:
            if client_id in self.active_clients:
                return api_error(429, duplicate=True)

            if not self.slots.acquire(blocking=False):
                return api_error(429)

            if client_id is not None:
                self.active_clients.add(client_id)

            if owner is not None:
                self.active_owners[owner] = (
                    self.active_owners.get(owner, 0) + 1
                )

        try:
            target = era.model_dump(
                include={"country_key", "year", "work_id"}
            )

            if (
                recording is None
                and isinstance(era, EraRequest)
                and part == "all"
                and self.workflow == "direct"
            ):
                recording = next(
                    iter(self.repository.find_recordings(era)),
                    None,
                )

            if recording is not None:
                target["recording_id"] = recording.recording_id

            future = asyncio.get_running_loop().run_in_executor(
                None,
                work,
            )

        except Exception:
            release_slot()
            raise

        return ResearchJob(control, future)

    @staticmethod
    def _requested_roles(
        part: ResearchPart,
    ) -> tuple[Role, ...]:

        if part == "epoch":
            return EPOCH_ROLES

        if part == "music":
            return ("musicologist",)

        return ACTIVE_ROLES

    def _reuse(
        self,
        era: ResearchScope,
        target: dict,
        run_id: UUID,
        control: RunControl,
        trace: list[TraceEvent],
        contexts: list[ContextMetadata],
        started: float,
        recording: CatalogRecording | None,
        owner: str,
        part: ResearchPart,
        force_refresh: bool,
        started_at: int,
        send: EventSink | None,
    ) -> ResearchResponse | ErrorResponse:

        if (
            isinstance(era, EraRequest)
            and recording is None
            and part == "all"
            and self.workflow == "direct"
        ):
            recording = next(
                iter(self.repository.find_recordings(era)),
                None,
            )

            if recording:
                target = {
                    **target,
                    "recording_id": recording.recording_id,
                }

        recording_id = (
            recording.recording_id
            if recording
            else None
        )

        snapshots = load_verified(
            self.repository,
            owner,
            era,
            recording_id,
            direct=self.workflow == "direct",
        )

        requested = self._requested_roles(part)

        if (
            isinstance(era, EraRequest)
            and part == "all"
            and recording is None
            and not self.repository.find_recordings(era)
        ):
            requested = EPOCH_ROLES

        if force_refresh:
            snapshots = {
                role: snapshot
                for role, snapshot in snapshots.items()
                if role not in requested
            }

            if part == "music":
                snapshots = {}

        pending = tuple(
            role
            for role in requested
            if role not in snapshots
            or not snapshots[role].complete
        )

        metrics = self._metrics(
            snapshots,
            recording_id or getattr(era, "work_id", None),
            pending,
        )

        for event in self._cache_events(run_id, metrics):
            control.checkpoint()
            trace.append(event)

            if send is not None:
                send(event.event, event)

        if not pending:
            cached = self._combine(
                self._empty(target, run_id, trace),
                snapshots,
                metrics,
                recording,
            )

            cached.country = getattr(era, "country", None)

            return cached

        fresh = self._run(
            era,
            target,
            run_id,
            control,
            trace,
            contexts,
            started,
            recording,
            pending,
        )

        control.checkpoint()

        if isinstance(fresh, ErrorResponse):
            if not snapshots:
                return fresh

            unavailable = self._empty(
                target,
                run_id,
                trace,
            ).model_copy(
                update={
                    "status": "failed",
                    "verification_status": "failed",
                    "unavailable_sources": list(pending),
                }
            )

            return self._combine(
                unavailable,
                snapshots,
                metrics,
                recording,
            )

        save_verified(
            self.repository,
            owner,
            era,
            recording_id,
            fresh,
            started_at,
            direct=self.workflow == "direct",
        )

        return self._combine(
            fresh,
            snapshots,
            metrics,
            recording,
        )

    @staticmethod
    def _metrics(
        snapshots,
        recording_id,
        pending,
        *,
        snapshot_only=False,
    ):

        complete_epoch = sum(
            role in snapshots and snapshots[role].complete
            for role in EPOCH_ROLES
        )

        music = snapshots.get("musicologist")

        return ContextCacheMetrics(
            epoch=(
                "hit"
                if complete_epoch == len(EPOCH_ROLES)
                else "partial"
                if any(role in snapshots for role in EPOCH_ROLES)
                else "miss"
            ),
            music=(
                ("hit" if music.complete else "partial")
                if music
                else ("miss" if recording_id else "not_requested")
            ),
            avoided_agents=sum(
                snapshot.complete and role not in pending
                for role, snapshot in snapshots.items()
            ),
            planned_roles=list(pending),
            snapshot_only=snapshot_only,
        )

    @staticmethod
    def _cache_events(
        run_id: UUID,
        metrics: ContextCacheMetrics,
    ) -> list[TraceEvent]:

        return [
            TraceEvent(
                run_id=run_id,
                cache_scope=scope,
                event=event,
                status=state,
                elapsed_ms=0,
                run_elapsed_ms=0,
                call_count=0,
            )
            for scope, state in (
                ("epoch", metrics.epoch),
                ("music", metrics.music),
            )
            if state != "not_requested"
            for event in (
                ("cache_hit", "cache_miss")
                if state == "partial"
                else (
                    "cache_hit"
                    if state == "hit"
                    else "cache_miss",
                )
            )
        ]

    @staticmethod
    def _empty(
        target: dict,
        run_id: UUID,
        trace: list[TraceEvent],
    ) -> ResearchResponse:

        model_calls = sum(event.event == "model_started" for event in trace)
        return ResearchResponse(
            **target,
            run_id=run_id,
            mode="cache",
            status="empty",
            verification_status="empty",
            recordings=[],
            published_claims=[],
            agents=[],
            agent_trace=trace,
            context_inspector=[],
            model_calls=model_calls,
            tool_calls=0,
            blocked_claims=0,
            verified_claims=0,
            elapsed_ms=0,
            token_usage=ResearchService._tokens(trace, model_calls),
        )

    @staticmethod
    def _combine(
        fresh: ResearchResponse,
        snapshots: dict[Role, VerifiedRole],
        metrics: ContextCacheMetrics,
        recording: CatalogRecording | None,
    ) -> ResearchResponse:

        claims = list(fresh.published_claims)
        narratives = list(fresh.narratives)
        checks = list(fresh.factchecks)

        agents = {
            agent.role: agent
            for agent in fresh.agents
        }

        contexts = list(fresh.context_inspector)

        fresh_roles = (
            {claim.role for claim in claims}
            | {item.role for item in narratives}
        )

        complete = set()

        for role, snapshot in snapshots.items():
            if role in fresh_roles:
                continue

            if snapshot.narrative is not None:
                narratives.append(
                    snapshot.narrative.model_copy(
                        update={"origin": "cache"}
                    )
                )

            identifiers = {
                claim.claim_id: f"cache-{role}-{claim.claim_id}"
                for claim in snapshot.claims
            }

            claims.extend(
                claim.model_copy(
                    update={
                        "claim_id": identifiers[claim.claim_id],
                        "origin": "cache",
                    }
                )
                for claim in snapshot.claims
            )

            for check in snapshot.checks:
                checks.append(
                    check.model_copy(
                        update={
                            "ref": len(checks) + 1,
                            "published_claim_id": identifiers[
                                check.published_claim_id
                            ],
                        }
                    )
                )

            if snapshot.complete:
                complete.add(role)

            source_count = len(
                {
                    item.source.source_id
                    for item in snapshot.materials
                }
            )

            contexts.append(
                ContextMetadata(
                    country_key=fresh.country_key,
                    year=fresh.year,
                    work_id=fresh.work_id,
                    recording_id=(
                        fresh.recording_id
                        if role == "musicologist"
                        else None
                    ),
                    role=role,
                    size_bytes=0,
                    selected_evidence_ids=[
                        item.evidence_id
                        for item in snapshot.materials
                    ],
                    selected_recording_ids=(
                        [fresh.recording_id]
                        if role == "musicologist"
                        and fresh.recording_id
                        else []
                    ),
                    excluded=[],
                    materials=snapshot.materials,
                )
            )

            contexts.extend(snapshot.diagnostics)

            if role not in agents:
                agents[role] = AgentStatus(
                    role=role,
                    status=snapshot.status,
                    origin="cache",
                    original_run_id=snapshot.run_id,
                    search_providers=snapshot.providers,
                    search_queries=snapshot.queries,
                    original_metrics=snapshot.metrics,
                    model_calls=0,
                    tool_calls=0,
                    task=ROLE_INSTRUCTIONS[role],
                    source_count=source_count,
                    formed_claims=len(snapshot.claims),
                    published_claims=len(snapshot.claims),
                    published_words=(
                        len(snapshot.narrative.text.split())
                        if snapshot.narrative is not None
                        else sum(
                            len(claim.text.split())
                            for claim in snapshot.claims
                        )
                    ),
                )

        all_roles = set(EPOCH_ROLES) | (
            {"musicologist"}
            if fresh.recording_id or fresh.work_id
            else set()
        )

        complete.update(
            role
            for role in fresh_roles
            if agents[role].status == "ok"
            and all(
                check.status == "ok"
                for check in fresh.factchecks
                if check.role == role
            )
        )

        metrics = metrics.model_copy(
            update={
                "ready_roles": [
                    role
                    for role in ACTIVE_ROLES
                    if role in complete
                ]
            }
        )

        if not snapshots:
            return fresh.model_copy(
                update={"context_cache": metrics}
            )

        return fresh.model_copy(
            update={
                "status": (
                    "ok"
                    if all_roles <= complete
                    and all(a.status == "ok" for a in agents.values())
                    else "partial"
                    if claims or narratives
                    else fresh.status
                ),
                "verification_status": (
                    "partial"
                    if (
                        any(
                            item.review_status == "unchecked"
                            for item in narratives
                        )
                        or any(
                            c.publication_status == "source_linked"
                            for c in checks
                        )
                    )
                    else fresh.verification_status
                    if fresh.factchecks or fresh.status == "failed"
                    else (
                        "partial"
                        if any(
                            not snapshot.complete
                            for snapshot in snapshots.values()
                        )
                        else "ok"
                    )
                ),
                "narratives": sorted(
                    narratives,
                    key=lambda item: ACTIVE_ROLES.index(item.role),
                ),
                "published_claims": sorted(
                    claims,
                    key=lambda claim: ACTIVE_ROLES.index(claim.role),
                ),
                "factchecks": checks,
                "agents": [
                    agents[role]
                    for role in ACTIVE_ROLES
                    if role in agents
                ],
                "context_inspector": contexts,
                **publication_metrics(checks),
                "source_count": len(
                    {
                        material.source.source_id
                        for context in contexts
                        for material in context.materials
                    }
                ),
                "recordings": [
                    filter_recording_playback(item)
                    for item in (
                        [recording]
                        if recording is not None
                        and "musicologist" in snapshots
                        else fresh.recordings
                    )
                ],
                "context_cache": metrics,
            }
        )

    def _run(
        self,
        era: ResearchScope,
        target: dict,
        run_id: UUID,
        control: RunControl,
        trace: list[TraceEvent],
        contexts: list[ContextMetadata],
        started: float,
        recording: CatalogRecording | None,
        active_roles: tuple[Role, ...] = ACTIVE_ROLES,
    ) -> ResearchResponse | ErrorResponse:

        direct_mode = self.workflow == "direct"

        # =========================================================
        # DIRECT LLM:
        # GigaChat — генерация.
        # Alice — проверка.
        # Внешний поиск и свидетельства не используются.
        # =========================================================

        if direct_mode:
            try:
                generator = (
                    self.generator_factory(control)
                    if self.generator_factory is not None
                    else GigaChatLLM(run_control=control)
                )
                checker_model = (
                    self.judge_factory()
                    if self.judge_factory is not None
                    else AliceClient()
                )

            except (ValueError, ModelCallError):
                return api_error(503, run_id)

            def factory(
                request: ResearchScope,
                role: AgentName,
            ) -> LLMClient:
                return generator

            if (
                recording is None
                and isinstance(era, EraRequest)
                and "musicologist" in active_roles
            ):
                recording = next(
                    iter(self.repository.find_recordings(era)),
                    None,
                )

                if recording is None:
                    active_roles = tuple(
                        role
                        for role in active_roles
                        if role != "musicologist"
                    )

            if not active_roles:
                return api_error(422, run_id)

            if recording is not None:
                target["recording_id"] = recording.recording_id

            research_scope = self._direct_scope(
                era,
                recording,
            )

            library = None
            editorial = False

            # В narrative_mode ContextBuilder не вызывается.
            context_builder = None
            factchecker = None

            narrative_factchecker = NarrativeFactChecker(
                checker_model
            )

            response_mode = generator.mode

        else:
            factory = self.model_factory
            assert factory is not None

            research_scope = era

            library = ResearchLibrary(
                self.repository,
                era,
                recording,
            )

            editorial = (
                isinstance(era, EraRequest)
                and any(
                    item.popularity_year is not None
                    for item in self.repository.find_recordings(era)
                )
            )

            checker_model = factory(
                era,
                "factchecker",
            )

            context_builder = ContextBuilder(
                library,
                max_bytes=20000 if editorial else 12000,
            )

            factchecker = FactChecker(
                library,
                checker_model,
                require_music_classification=False,
                max_output_tokens=2500,
            )

            narrative_factchecker = None
            response_mode = checker_model.mode

        control.checkpoint()

        materials: dict[Role, dict[str, ContextMaterial]] = {}
        published: dict[int, PublishedClaim] = {}
        narratives: dict[Role, PublishedNarrative] = {}

        processed_claims = 0
        duplicates: set[int] = set()

        quality_diagnostics = {}
        category_statuses = {}
        creation_counts = {}
        compound_groups = {}

        def on_category(
            role: Role,
            execution: AgentExecution,
            checked: list[CheckedClaim],
            research_ms: int,
            verification_ms: int,
        ) -> None:

            nonlocal processed_claims

            control.checkpoint()

            available = {}

            # Свидетельства используются только старым тестовым
            # сценарием, не рабочим Direct LLM.
            if library is not None:
                for evidence in library.verification_evidence(
                    era,
                    role,
                ):
                    source = library.get_source(
                        evidence.source_id
                    )

                    if (
                        source is not None
                        and source.source_id == evidence.source_id
                        and source.url
                    ):
                        available[evidence.evidence_id] = (
                            ContextMaterial(
                                evidence_id=evidence.evidence_id,
                                fragment=evidence.fragment,
                                source=source,
                                music_entity=evidence.music_entity,
                            )
                        )

            materials[role] = available

            if execution.result.narrative.strip():
                selected_ids = {
                    evidence_id
                    for context in contexts
                    if context.role == role
                    for evidence_id in context.selected_evidence_ids
                }

                narrative = PublishedNarrative(
                    role=role,
                    text=execution.result.narrative,
                    review_status=(
                        "model_reviewed"
                        if execution.narrative_review_status
                        == "model_reviewed"
                        else "unchecked"
                    ),
                    review_reason=execution.narrative_review_reason,
                    recording_id=(
                        target.get("recording_id")
                        if role == "musicologist"
                        else None
                    ),
                    sources=[
                        SupportingSource(
                            evidence_id=key,
                            source=available[key].source,
                        )
                        for key in sorted(selected_ids)
                        if key in available
                    ],
                )

                narratives[role] = narrative
                category_statuses[role] = "ok"

                control.publish({
                    "event": "category_processed",
                    "role": role,
                    "status": "ok",
                    "elapsed_ms": research_ms + verification_ms,
                    "claims": [],
                    "narrative": narrative,
                    "research_ms": research_ms,
                    "verification_ms": verification_ms,
                    "reason": narrative.review_reason,
                })

                return

            category_claims = self._published_claims(
                checked,
                available,
                processed_claims,
                len(published),
                duplicates,
            )

            processed_claims += len(checked)
            published.update(category_claims)

            status = execution.result.status
            codes = []

            search = (
                library.searches.get(role)
                if library is not None
                else None
            )

            for group_number, group in enumerate(
                execution.split_groups,
                1,
            ):
                decisions = {
                    item.publishable
                    for item in checked
                    if item.claim.claim_id in group
                }

                for identifier in group:
                    compound_groups[role, identifier] = group_number

                if (
                    len(decisions) > 1
                    and "PARTIALLY_SUPPORTED_CLAIM" not in codes
                ):
                    codes.append("PARTIALLY_SUPPORTED_CLAIM")

            if editorial and category_claims:
                claims = list(category_claims.values())

                history = [
                    claim
                    for claim in claims
                    if claim.music_category in {
                        "composition_creation",
                        "recording_process",
                    }
                ]

                history_words = sum(
                    len(claim.text.split())
                    for claim in history
                )

                creation_counts[role] = history_words

                overview_words = (
                    sum(
                        len(claim.text.split())
                        for claim in claims
                    )
                    - history_words
                )

                if (
                    role == "musicologist"
                    and history_words < 60
                ):
                    codes.append("SONG_CREATION_INCOMPLETE")

                if overview_words < 75 or len(claims) < 2:
                    codes.append("COVERAGE_TOO_SHORT")

                if len({
                    publisher_id(source.source.url)
                    for claim in claims
                    for source in claim.sources
                }) < 2:
                    codes.append("INSUFFICIENT_SOURCE_DIVERSITY")

            if (
                any(
                    item.reason == "context_limit"
                    for context in contexts
                    if context.role == role
                    for item in context.excluded
                )
                and (codes or not category_claims)
            ):
                codes.append("CONTEXT_LIMIT_EXCEEDED")

            if not category_claims:
                if checked:
                    codes.append("ALL_CLAIMS_BLOCKED")

                elif search and not available and search.shortfall:
                    codes.append(search.shortfall)

            if codes:
                quality_diagnostics[role] = codes

            diagnostic = (
                codes[0]
                if codes
                else execution.result.reason_code
            )

            if status == "ok" and not category_claims:
                status = "empty"

            elif status == "ok" and (
                diagnostic
                or any(
                    item.verification.status != "ok"
                    for item in checked
                )
            ):
                status = "partial"

            category_statuses[role] = status

            control.publish({
                "event": "category_processed",
                "role": role,
                "status": status,
                "elapsed_ms": research_ms + verification_ms,
                "claims": list(category_claims.values()),
                "research_ms": research_ms,
                "verification_ms": verification_ms,
                "reason": diagnostic,
            })

        graph = ResearchOrchestrator(
            context_builder,
            lambda role: factory(research_scope, role),
            factchecker=factchecker,
            active_roles=active_roles,

            # Поиск не запускается.
            prepare_role=(
                lambda role: library.collect_role(
                    self.source_provider, control, role
                )
            ) if not direct_mode and self.source_provider is not None else None,

            parallelism=2,
            narrative_mode=direct_mode,
            narrative_factchecker=narrative_factchecker,
        )

        result = graph.run(
            research_scope,
            control=control,
            on_category=on_category,
        )

        control.checkpoint()

        if all(
            run.result.reason_code in UNAVAILABLE_CODES
            for run in result.executions.values()
        ):
            return api_error(503, run_id)

        if library is not None:
            available_recordings = {
                item.recording_id: item
                for item in library.find_recordings(era)
            }

        else:
            available_recordings = (
                {recording.recording_id: recording}
                if recording is not None
                else {}
            )

        selected_sources = {
            role: set()
            for role in result.executions
        }

        for context in contexts:
            available = materials.get(
                context.checked_claim_role or context.role,
                {},
            )

            context.materials = [
                available[key]
                for key in context.selected_evidence_ids
                if key in available
            ]

            if context.role != "factchecker":
                selected_sources[context.role].update(
                    item.source.source_id
                    for item in context.materials
                )

            for key in context.selected_recording_ids:
                item = available_recordings.get(key)

                if item is not None:
                    context.recordings.append(
                        ContextRecording(
                            recording_id=key,
                            title=item.title,
                            artist=item.artist,
                            release_year=item.release_year,
                        )
                    )

        published_claims = list(published.values())

        blocked = (
            sum(
                len(run.result.claims)
                for run in result.executions.values()
            )
            - len(published_claims)
        )

        status = result.status

        published_roles = (
            {claim.role for claim in published_claims}
            | set(narratives)
        )

        if status == "ok" and (
            result.executions.keys() - published_roles
            or result.verification_status in {"failed", "partial"}
            or quality_diagnostics
        ):
            status = "partial"

        factchecks = []

        for index, checked in enumerate(
            result.checked_claims,
            1,
        ):
            claim = checked.claim
            verification = checked.verification

            public = published.get(index)
            code = verification.reason_code

            if index in duplicates:
                stage = "deduplication"
                code = "DUPLICATE_CLAIM"

            elif public:
                stage = "published"

            elif code == "SOURCE_MISSING":
                stage = "evidence"

            elif code == "CONTEXT_LIMIT_EXCEEDED":
                stage = "context"

            elif verification.status in {
                "error",
                "timeout",
                "invalid",
            }:
                stage = "factchecker"

            elif code:
                stage = "validation"

            elif verification.verdict.status != "supported":
                stage = "factchecker"
                code = verification.verdict.status.upper()

            else:
                stage = "publication"
                code = "PUBLICATION_GATE_BLOCKED"

            factchecks.append(
                FactcheckEntry(
                    publication_status=(
                        public.publication_status
                        if public
                        else "blocked"
                    ),
                    ref=index,
                    role=claim.role,
                    compound_group=compound_groups.get(
                        (claim.role, claim.claim_id)
                    ),
                    checked_source_ids=[
                        materials[claim.role][key].source.source_id
                        for key in claim.evidence_ids
                        if key in materials.get(claim.role, {})
                    ],
                    context_ref=checked.context_ref,
                    published_claim_id=(
                        public.claim_id
                        if public
                        else None
                    ),
                    cited_evidence_ids=claim.evidence_ids,
                    verdict_evidence_ids=(
                        verification.verdict.evidence_ids
                    ),
                    support_lines=verification.verdict.support_lines,
                    support_ids=verification.verdict.support_ids,
                    verdict=verification.verdict.status,
                    status=verification.status,
                    diagnostic_code=code,
                    stage=stage,
                    checked_text=claim.text,
                    verdict_reason=verification.verdict.reason,
                )
            )

        agents = []

        for role, run in result.executions.items():
            role_claims = [
                claim
                for claim in published_claims
                if claim.role == role
            ]

            formed = len(run.result.claims)

            search = (
                library.searches.get(role)
                if library is not None
                else None
            )

            codes = quality_diagnostics.get(role, [])

            agents.append(
                AgentStatus(
                    role=role,
                    status=category_statuses.get(
                        role,
                        run.result.status,
                    ),
                    diagnostic_code=run.result.reason_code,
                    model_calls=run.model_calls,
                    tool_calls=run.tool_calls,
                    task=ROLE_INSTRUCTIONS[role],
                    search_queries=(
                        list(search.queries)
                        if search
                        else []
                    ),
                    found_documents=(
                        search.found_documents
                        if search
                        else None
                    ),
                    discovered_urls=(
                        list(search.discovered_urls)
                        if search
                        else []
                    ),
                    received_urls=(
                        list(search.received_urls)
                        if search
                        else []
                    ),
                    source_issues=(
                        dict(search.issues)
                        if search
                        else {}
                    ),
                    search_coverage=(
                        list(search.coverage)
                        if search
                        else []
                    ),
                    provider_counts=(
                        dict(search.provider_counts)
                        if search
                        else {}
                    ),
                    missing_topics=(
                        list(search.missing_topics)
                        if search
                        else []
                    ),
                    search_stop_reason=(
                        search.stop_reason
                        if search
                        else None
                    ),
                    search_providers=(
                        list(search.providers)
                        if search
                        else []
                    ),
                    external_search_calls=(
                        search.external_calls
                        if search
                        else 0
                    ),
                    fallback_reason=(
                        search.fallback_reason
                        if search
                        else None
                    ),
                    evidence_cache=(
                        search.evidence_cache
                        if search
                        else "skipped"
                    ),
                    search_cache=(
                        search.search_cache
                        if search
                        else "skipped"
                    ),
                    saved_evidence=(
                        search.saved_evidence
                        if search
                        else 0
                    ),
                    search_ms=(
                        search.search_ms
                        if search
                        else 0
                    ),
                    fragment_count=sum(
                        len(item.fragment.splitlines())
                        for item in materials.get(role, {}).values()
                    ),
                    refinement_reason=(
                        search.refinement_reason
                        if search
                        else None
                    ),
                    refinement_added=(
                        search.refinement_added
                        if search
                        else 0
                    ),
                    search_shortfall=(
                        search.shortfall
                        if search
                        else None
                    ),
                    creation_words=creation_counts.get(role, 0),
                    quality_codes=codes,
                    generated_texts=list(run.generated_texts),
                    duplicate_count=run.duplicate_count + sum(
                        entry.stage == "deduplication"
                        and entry.role == role
                        for entry in factchecks
                    ),
                    source_count=len(selected_sources[role]),
                    formed_claims=formed,
                    published_claims=len(role_claims),
                    blocked_claims=formed - len(role_claims),
                    published_words=(
                        len(narratives[role].text.split())
                        if role in narratives
                        else sum(
                            len(claim.text.split())
                            for claim in role_claims
                        )
                    ),
                    publication_diagnostic=(
                        codes[0]
                        if codes
                        else run.result.reason_code
                        or (
                            None
                            if role_claims or role in narratives
                            else "NO_CLAIMS"
                        )
                    ),
                )
            )

        music_run = result.executions.get("musicologist")

        selected_ids = (
            set(music_run.result.recording_ids)
            if music_run
            else set()
        )

        recordings = [
            item
            for item in available_recordings.values()
            if item.recording_id in selected_ids
        ]

        if "musicologist" in narratives and recording is not None:
            recordings = [recording]

        return ResearchResponse(
            **target,
            country=getattr(research_scope, "country", None),
            run_id=run_id,
            mode=response_mode,
            status=status,
            verification_status=(
                "partial"
                if any(
                    c.publication_status == "source_linked"
                    for c in published_claims
                )
                else result.verification_status
            ),
            recordings=[
                filter_recording_playback(item)
                for item in recordings
            ],
            published_claims=published_claims,
            narratives=list(narratives.values()),
            agents=agents,
            agent_trace=trace,
            context_inspector=contexts,
            factchecks=factchecks,
            model_calls=result.model_calls,
            tool_calls=result.tool_calls,
            blocked_claims=blocked,
            **publication_metrics(factchecks),
            source_count=len({
                item.source.source_id
                for context in contexts
                for item in context.materials
            }),
            unavailable_sources=(
                library.unavailable
                if library is not None
                else []
            ),
            elapsed_ms=round(
                (monotonic() - started) * 1000
            ),
            token_usage=self._tokens(trace, result.model_calls),
        )

    @staticmethod
    def _tokens(
        trace: list[TraceEvent],
        model_calls: int,
    ) -> TokenUsage | None:

        if model_calls == 0:
            return TokenUsage(
                prompt_tokens=0, completion_tokens=0, total_tokens=0,
                measured_calls=0, complete=True,
            )

        # A verification summary may repeat the last Alice attempt's metrics.
        # Only model_finished represents an individual provider call.
        measured = {}
        for event in trace:
            if event.event != "model_finished" or event.cache_scope is not None:
                continue
            if event.prompt_tokens is None and event.completion_tokens is None and event.total_tokens is None:
                continue
            key = (event.run_id, event.role, event.category_role, event.call_count)
            measured.setdefault(key, event)

        if not measured:
            return None

        prompt = [
            event.prompt_tokens
            for event in measured.values()
            if event.prompt_tokens is not None
        ]

        completion = [
            event.completion_tokens
            for event in measured.values()
            if event.completion_tokens is not None
        ]

        return TokenUsage(
            prompt_tokens=sum(prompt) if prompt else None,
            completion_tokens=(
                sum(completion)
                if completion
                else None
            ),
            total_tokens=sum(
                event.total_tokens if event.total_tokens is not None
                else (event.prompt_tokens or 0) + (event.completion_tokens or 0)
                for event in measured.values()
            ),
            measured_calls=len(measured),
            complete=len(prompt) == len(completion) == model_calls,
        )

    def _published_claims(
        self,
        checked: list[CheckedClaim],
        available: dict[str, ContextMaterial],
        processed_claims: int,
        published_count: int,
        duplicates: set[int],
    ) -> dict[int, PublishedClaim]:

        published = {}

        keys = {
            finding_key(
                item.claim.text,
                item.claim.recording_id,
                item.claim.music_category,
            )
            for item in checked
            if item.verification.verdict.status in {
                "contradicted",
                "insufficient",
            }
        }

        for index, item in enumerate(
            checked,
            processed_claims + 1,
        ):
            if not item.publishable:
                continue

            claim = item.claim

            if claim.role != "musicologist" and any(
                value is not None
                for value in (
                    claim.recording_id,
                    claim.music_entity,
                    claim.music_category,
                )
            ):
                continue

            evidence_ids = item.verification.verdict.evidence_ids

            if all(
                evidence_id in available
                for evidence_id in evidence_ids
            ):
                text = (
                    item.verification.linked_text
                    or claim.text
                )

                key = finding_key(
                    text,
                    claim.recording_id,
                    claim.music_category,
                )

                if key in keys:
                    duplicates.add(index)
                    continue

                keys.add(key)

                published[index] = PublishedClaim(
                    claim_id=(
                        f"claim-{published_count + len(published) + 1}"
                    ),
                    role=claim.role,
                    text=text,
                    publication_status=item.publication_status,
                    recording_id=claim.recording_id,
                    music_entity=claim.music_entity,
                    music_category=claim.music_category,
                    sources=[
                        SupportingSource(
                            evidence_id=evidence_id,
                            source=available[evidence_id].source,
                        )
                        for evidence_id in evidence_ids
                    ],
                )

        return published
