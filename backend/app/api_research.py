import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from threading import BoundedSemaphore, Lock
from time import monotonic
from uuid import UUID, uuid4

from pydantic import BaseModel

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import ResearchScope, Role
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.gigachat_client import GigaChatLLM
from backend.app.agents.graph import ResearchOrchestrator, ResearchResult
from backend.app.agents.llm import LLMClient
from backend.app.agents.observability import ResearchCancelled, RunControl
from backend.app.api_contracts import (
    AgentName, AgentStatus, ContextMaterial, ContextMetadata, ErrorDetails, ErrorResponse, PublishedClaim,
    ResearchResponse, ResearchTarget, SupportingSource, TraceEvent,
)
from backend.app.catalog.repository import CatalogRepository, CatalogSource
from backend.app.catalog.research_sources import ResearchLibrary, WikimediaSources


logger = logging.getLogger(__name__)
ModelFactory = Callable[[ResearchScope, AgentName], LLMClient]
ResearchOutcome = ResearchResponse | ErrorResponse | None
EventSink = Callable[[str, BaseModel], None]

ERRORS = {
    400: ("BAD_REQUEST", "The request could not be processed."),
    404: ("NOT_FOUND", "The requested resource was not found."),
    405: ("METHOD_NOT_ALLOWED", "This method is not allowed."),
    422: ("INVALID_REQUEST", "Provide a supported country, a year from 1960 to 2020 and the documented fields."),
    429: ("RESEARCH_LIMIT", "All research slots are in use. Try again when a run ends."),
    500: ("INTERNAL_ERROR", "An internal error occurred."),
    503: ("MODEL_UNAVAILABLE", "The configured model provider is unavailable."),
}
UNAVAILABLE_CODES = {"MODEL_INIT_ERROR", "MODEL_INIT_TIMEOUT", "MODEL_ERROR", "MODEL_TIMEOUT"}


def api_error(
    status: int, run_id: UUID | None = None, *, recording: bool = False, duplicate: bool = False,
) -> ErrorResponse:
    code, message = ERRORS.get(status, ("HTTP_ERROR", "The request could not be completed."))
    if recording:
        code, message = "RECORDING_NOT_FOUND", "The recording was not found in the selected era."
    if duplicate:
        code, message = "RESEARCH_IN_PROGRESS", "This tab still has a research run in progress."
    return ErrorResponse(error=ErrorDetails(code=code, message=message, status=status, run_id=run_id))


class ResearchStarted(ResearchTarget):
    run_id: UUID


@dataclass
class ResearchJob:
    control: RunControl
    result: asyncio.Future[ResearchOutcome]


class ResearchService:
    def __init__(
        self, repository: CatalogRepository, model_factory: ModelFactory | None, max_concurrent: int,
    ):
        self.repository = repository
        self.model_factory = model_factory
        self.source_provider = WikimediaSources(repository) if model_factory is None else None
        self.slots = BoundedSemaphore(max_concurrent)
        self.active_clients: set[UUID] = set()
        self.admission_lock = Lock()

    def start(
        self, era: ResearchScope, send: EventSink | None = None, *, client_id: UUID | None = None,
    ) -> ResearchJob | ErrorResponse:
        run_id = uuid4()
        started = monotonic()
        trace: list[TraceEvent] = []
        contexts: list[ContextMetadata] = []
        event_lock = Lock()

        def observe(entry: dict) -> None:
            if control.cancelled.is_set():
                return
            with event_lock:
                event = TraceEvent(
                    run_id=run_id, role=entry["role"], event=entry["event"],
                    status=entry.get("status", "running"), elapsed_ms=entry["elapsed_ms"],
                    run_elapsed_ms=round((monotonic() - started) * 1000),
                    call_count=entry.get("call", 0), diagnostic_code=entry.get("reason"),
                    tool=entry.get("tool"),
                    prompt_tokens=entry.get("prompt_tokens"),
                    completion_tokens=entry.get("completion_tokens"),
                    finish_reason=entry.get("finish_reason"),
                    provider_stage=entry.get("provider_stage"),
                )
                trace.append(event)
                context = entry.get("context")
                if context is not None:
                    contexts.append(ContextMetadata(**target, role=event.role, **context))
                if send is not None:
                    send(event.event, event)

        control = RunControl(observe)

        def release_slot() -> None:
            with self.admission_lock:
                if client_id is not None:
                    self.active_clients.remove(client_id)
                self.slots.release()

        def work() -> ResearchOutcome:
            try:
                control.checkpoint()
                if send is not None:
                    send("research_started", ResearchStarted(run_id=run_id, **target))
                outcome = self._run(era, target, run_id, control, trace, contexts, started)
            except ResearchCancelled:
                return None
            except Exception:
                logger.error("Research failed with INTERNAL_ERROR (run_id=%s)", run_id)
                outcome = api_error(500, run_id)
            finally:
                release_slot()

            if send is not None and not control.cancelled.is_set():
                name = "error" if isinstance(outcome, ErrorResponse) else "research_finished"
                send(name, outcome)
            return outcome

        with self.admission_lock:
            if client_id in self.active_clients:
                return api_error(429, duplicate=True)
            if not self.slots.acquire(blocking=False):
                return api_error(429)
            if client_id is not None:
                self.active_clients.add(client_id)

        try:
            target = era.model_dump(include={"country_key", "year", "work_id"})
            future = asyncio.get_running_loop().run_in_executor(None, work)
        except Exception:
            release_slot()
            raise
        return ResearchJob(control, future)

    def _run(
        self, era: ResearchScope, target: dict, run_id: UUID, control: RunControl,
        trace: list[TraceEvent], contexts: list[ContextMetadata], started: float,
    ) -> ResearchResponse | ErrorResponse:
        factory = self.model_factory
        if factory is None:
            try:
                live = GigaChatLLM(run_control=control)
            except ValueError:
                return api_error(503, run_id)

            def factory(request: ResearchScope, role: AgentName) -> LLMClient:
                return live

        library = ResearchLibrary(self.repository, era)
        if self.source_provider is not None:
            library.collect(self.source_provider, control)
        control.checkpoint()
        checker_model = factory(era, "factchecker")
        graph = ResearchOrchestrator(
            ContextBuilder(library), lambda role: factory(era, role),
            factchecker=FactChecker(library, checker_model),
        )
        result = graph.run(era, control=control)
        control.checkpoint()
        if all(run.result.reason_code in UNAVAILABLE_CODES for run in result.executions.values()):
            return api_error(503, run_id)

        materials: dict[Role, dict[str, ContextMaterial]] = {}
        sources: dict[str, CatalogSource | None] = {}
        for role in result.executions:
            materials[role] = {}
            for evidence in library.find_evidence(era, role):
                if evidence.source_id not in sources:
                    sources[evidence.source_id] = library.get_source(evidence.source_id)
                source = sources[evidence.source_id]
                if source is not None:
                    materials[role][evidence.evidence_id] = ContextMaterial(
                        evidence_id=evidence.evidence_id, fragment=evidence.fragment, source=source,
                    )

        all_materials = {key: item for role in materials.values() for key, item in role.items()}
        for context in contexts:
            available = all_materials if context.role == "factchecker" else materials.get(context.role, {})
            context.materials = [available[key] for key in context.selected_evidence_ids if key in available]

        published_claims = self._published_claims(result, materials)
        blocked = sum(len(run.result.claims) for run in result.executions.values()) - len(published_claims)
        status = result.status
        published_roles = {claim.role for claim in published_claims}
        if status == "ok" and (
            result.executions.keys() - published_roles or result.verification_status in {"failed", "partial"}
        ):
            status = "partial"

        selected_ids = set(result.executions["musicologist"].result.recording_ids)
        recordings = [
            recording for recording in library.find_recordings(era)
            if recording.recording_id in selected_ids
        ]
        return ResearchResponse(
            **target, run_id=run_id, mode=checker_model.mode,
            status=status, verification_status=result.verification_status,
            recordings=recordings, published_claims=published_claims,
            agents=[
                AgentStatus(
                    role=run.result.role, status=run.result.status,
                    diagnostic_code=run.result.reason_code, model_calls=run.model_calls,
                    tool_calls=run.tool_calls,
                    source_count=len({item.source.source_id for item in materials[run.result.role].values()}),
                    published_words=sum(len(claim.text.split()) for claim in published_claims if claim.role == run.result.role),
                )
                for run in result.executions.values()
            ],
            agent_trace=trace, context_inspector=contexts, model_calls=result.model_calls,
            tool_calls=result.tool_calls, blocked_claims=blocked,
            verified_claims=sum(item.verification.status == "ok" for item in result.checked_claims),
            source_count=len({item.source.source_id for item in all_materials.values()}),
            unavailable_sources=library.unavailable,
            elapsed_ms=round((monotonic() - started) * 1000),
        )

    def _published_claims(
        self, result: ResearchResult, materials: dict[Role, dict[str, ContextMaterial]],
    ) -> list[PublishedClaim]:
        published = []
        for claim in result.published_claims:
            available = materials[claim.role]
            if all(evidence_id in available for evidence_id in claim.evidence_ids):
                published.append(PublishedClaim(
                    claim_id=f"claim-{len(published) + 1}", role=claim.role, text=claim.text,
                    recording_id=claim.recording_id,
                    sources=[
                        SupportingSource(evidence_id=evidence_id, source=available[evidence_id].source)
                        for evidence_id in claim.evidence_ids
                    ],
                ))
        return published
