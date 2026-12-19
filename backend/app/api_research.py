import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from threading import BoundedSemaphore, Lock
from time import monotonic
from uuid import UUID, uuid4

from pydantic import BaseModel

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import EraRequest
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.gigachat_client import GigaChatLLM
from backend.app.agents.graph import ResearchOrchestrator, ResearchResult
from backend.app.agents.llm import LLMClient
from backend.app.agents.observability import ResearchCancelled, RunControl
from backend.app.api_contracts import (
    AgentName, AgentStatus, ContextMetadata, ErrorDetails, ErrorResponse, PublishedClaim,
    ResearchResponse, SupportingSource, TraceEvent,
)
from backend.app.catalog.repository import CatalogRepository


logger = logging.getLogger(__name__)
ModelFactory = Callable[[EraRequest, AgentName], LLMClient]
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


def api_error(status: int, run_id: UUID | None = None, *, recording: bool = False) -> ErrorResponse:
    code, message = ERRORS.get(status, ("HTTP_ERROR", "The request could not be completed."))
    if recording:
        code, message = "RECORDING_NOT_FOUND", "The recording was not found in the selected era."
    return ErrorResponse(error=ErrorDetails(code=code, message=message, status=status, run_id=run_id))


class ResearchStarted(EraRequest):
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
        self.slots = BoundedSemaphore(max_concurrent)

    def start(self, era: EraRequest, send: EventSink | None = None) -> ResearchJob | ErrorResponse:
        if not self.slots.acquire(blocking=False):
            return api_error(429)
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
                )
                trace.append(event)
                context = entry.get("context")
                if context is not None:
                    contexts.append(ContextMetadata(**era.model_dump(), role=event.role, **context))
                if send is not None:
                    send(event.event, event)

        control = RunControl(observe)

        def work() -> ResearchOutcome:
            try:
                control.checkpoint()
                if send is not None:
                    send("research_started", ResearchStarted(run_id=run_id, **era.model_dump()))
                outcome = self._run(era, run_id, control, trace, contexts, started)
            except ResearchCancelled:
                return None
            except Exception:
                logger.error("Research failed with INTERNAL_ERROR (run_id=%s)", run_id)
                outcome = api_error(500, run_id)
            finally:
                self.slots.release()

            if send is not None and not control.cancelled.is_set():
                name = "error" if isinstance(outcome, ErrorResponse) else "research_finished"
                send(name, outcome)
            return outcome

        try:
            future = asyncio.get_running_loop().run_in_executor(None, work)
        except Exception:
            self.slots.release()
            raise
        return ResearchJob(control, future)

    def _run(
        self, era: EraRequest, run_id: UUID, control: RunControl,
        trace: list[TraceEvent], contexts: list[ContextMetadata], started: float,
    ) -> ResearchResponse | ErrorResponse:
        factory = self.model_factory
        if factory is None:
            try:
                live = GigaChatLLM(run_control=control)
            except ValueError:
                return api_error(503, run_id)

            def factory(request: EraRequest, role: AgentName) -> LLMClient:
                return live

        checker_model = factory(era, "factchecker")
        graph = ResearchOrchestrator(
            ContextBuilder(self.repository), lambda role: factory(era, role),
            factchecker=FactChecker(self.repository, checker_model),
        )
        result = graph.run(era, control=control)
        control.checkpoint()
        if all(run.result.reason_code in UNAVAILABLE_CODES for run in result.executions.values()):
            return api_error(503, run_id)

        published_claims = self._published_claims(result)
        blocked = sum(len(run.result.claims) for run in result.executions.values()) - len(published_claims)
        status = result.status
        if status == "ok" and (blocked or result.verification_status in {"failed", "partial"}):
            status = "partial"

        selected_ids = set(result.executions["musicologist"].result.recording_ids)
        recordings = [
            recording for recording in self.repository.find_recordings(era)
            if recording.recording_id in selected_ids
        ]
        return ResearchResponse(
            **era.model_dump(), run_id=run_id, mode=checker_model.mode,
            status=status, verification_status=result.verification_status,
            recordings=recordings, published_claims=published_claims,
            agents=[
                AgentStatus(
                    role=run.result.role, status=run.result.status,
                    diagnostic_code=run.result.reason_code, model_calls=run.model_calls,
                    tool_calls=run.tool_calls,
                )
                for run in result.executions.values()
            ],
            agent_trace=trace, context_inspector=contexts, model_calls=result.model_calls,
            tool_calls=result.tool_calls, blocked_claims=blocked,
            elapsed_ms=round((monotonic() - started) * 1000),
        )

    def _published_claims(self, result: ResearchResult) -> list[PublishedClaim]:
        published = []
        citations = {}
        for claim in result.published_claims:
            if claim.role not in citations:
                citations[claim.role] = {}
                for evidence in self.repository.find_evidence(result.request, claim.role):
                    source = self.repository.get_source(evidence.source_id)
                    if source is not None:
                        citations[claim.role][evidence.evidence_id] = source
            sources = citations[claim.role]
            if all(evidence_id in sources for evidence_id in claim.evidence_ids):
                published.append(PublishedClaim(
                    claim_id=f"claim-{len(published) + 1}", role=claim.role, text=claim.text,
                    recording_id=claim.recording_id,
                    sources=[
                        SupportingSource(evidence_id=evidence_id, source=sources[evidence_id])
                        for evidence_id in claim.evidence_ids
                    ],
                ))
        return published
