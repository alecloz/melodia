from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from threading import Event
from time import monotonic
from typing import Annotated, Callable, Literal, TypedDict

from langgraph.graph import StateGraph, START, END
from langgraph.runtime import Runtime

from backend.app.agents.context import ContextBuilder
from backend.app.agents.evidence_quality import DEPENDENT
from backend.app.agents.factcheck_contract import factcheck_mode, TECHNICAL
from backend.app.agents.contracts import Claim, ResearchScope, Role, RoleResult, Verdict
from backend.app.agents.factchecker import (
    FactChecker,
    VerificationResult,
)
from backend.app.agents.llm import LLMClient
from backend.app.agents.narrative_factchecker import NarrativeFactChecker
from backend.app.agents.observability import ResearchCancelled, RunControl
from backend.app.agents.runtime import (
    AgentHarness,
    AgentExecution,
)
from backend.app.agents.tools import ToolRegistry


ACTIVE_ROLES: tuple[Role, ...] = (
    "musicologist",
    "historian",
    "cultural_expert",
    "economist",
    "political_scientist",
)


def merge_executions(
    left: dict[str, AgentExecution],
    right: dict[str, AgentExecution],
) -> dict[str, AgentExecution]:
    """Объединяет результаты независимых ветвей."""

    merged = dict(left)

    for role, execution in right.items():
        if role in merged and merged[role] != execution:
            raise ValueError("Conflicting execution results")

        merged[role] = execution

    return merged


@dataclass(frozen=True, init=False)
class CheckedClaim:
    """Неизменяемый снимок тезиса и результата его проверки."""

    _claim_json: str
    _verdict_json: str
    _status: Literal["ok", "skipped", "timeout", "invalid", "error"]
    _reason_code: str | None
    _model_calls: int
    _context_size_bytes: int
    _mode: str
    _linked_text: str | None
    context_ref: str | None

    def __init__(
        self,
        claim: Claim,
        verification: VerificationResult,
        context_ref: str | None = None,
    ):
        # Храним неизменяемые значения, а наружу возвращаем копии.
        # frozen=True сам по себе не защищает вложенные модели и списки.
        object.__setattr__(self, "_claim_json", claim.model_dump_json())
        object.__setattr__(self, "_verdict_json", verification.verdict.model_dump_json())
        object.__setattr__(self, "_status", verification.status)
        object.__setattr__(self, "_reason_code", verification.reason_code)
        object.__setattr__(self, "_model_calls", verification.model_calls)
        object.__setattr__(self, "_context_size_bytes", verification.context_size_bytes)
        object.__setattr__(self, "_mode", factcheck_mode())
        object.__setattr__(self, "_linked_text", verification.linked_text)
        object.__setattr__(self, "context_ref", context_ref)

    @property
    def claim(self) -> Claim:
        return Claim.model_validate_json(self._claim_json)

    @property
    def verification(self) -> VerificationResult:
        return VerificationResult(
            verdict=Verdict.model_validate_json(self._verdict_json),
            status=self._status,
            reason_code=self._reason_code,
            model_calls=self._model_calls,
            context_size_bytes=self._context_size_bytes,
            linked_text=self._linked_text,
        )

    @property
    def publishable(self) -> bool:
        return self.publication_status != "blocked"

    @property
    def publication_status(self) -> str:
        claim = self.claim
        verification = self.verification
        verdict = verification.verdict
        if (verdict.claim_id != claim.claim_id or DEPENDENT.search(claim.text)
                or not verdict.evidence_ids or not set(verdict.evidence_ids).issubset(claim.evidence_ids)):
            return "blocked"
        if verdict.status == "supported" and verification.status == "ok" and not verification.reason_code:
            return "verified"
        if (self._mode == "balanced" and verdict.status == "unverified"
                and verification.status in {"invalid", "error", "timeout"}
                and verification.reason_code in TECHNICAL - {"SOURCE_MISSING"} and self._linked_text):
            return "source_linked"
        return "blocked"


class ResearchState(TypedDict, total=False):
    """Общее состояние графа исследования."""

    request: ResearchScope

    executions: Annotated[
        dict[str, AgentExecution],
        merge_executions,
    ]

    status: str


@dataclass(frozen=True)
class RolePipeline:
    control: RunControl
    on_finished: Callable[[Role, AgentExecution, int], None]
    music_started: Event


@dataclass(frozen=True)
class ResearchResult:
    """Результат исследования и проверки утверждений."""

    request: ResearchScope
    status: str
    executions: dict[str, AgentExecution]

    verification_status: str = "not_run"

    checked_claims: list[CheckedClaim] = field(
        default_factory=list
    )

    @property
    def research_model_calls(self) -> int:
        return sum(
            execution.model_calls
            for execution in self.executions.values()
        )

    @property
    def verification_model_calls(self) -> int:
        return sum(
            item.verification.model_calls
            for item in self.checked_claims
        ) + sum(
            execution.narrative_review_calls
            for execution in self.executions.values()
        )

    @property
    def model_calls(self) -> int:
        return (
            self.research_model_calls
            + self.verification_model_calls
        )

    @property
    def tool_calls(self) -> int:
        return sum(
            execution.tool_calls
            for execution in self.executions.values()
        )

    @property
    def published_claims(self) -> list[Claim]:
        """Возвращает только разрешённые к публикации тезисы."""

        return [
            item.claim.model_copy(
                update={
                    "text": item.verification.linked_text or item.claim.text,
                    "evidence_ids": list(
                        item.verification.verdict.evidence_ids
                    ),
                },
                deep=True,
            )
            for item in self.checked_claims
            if item.publishable
        ]


class ResearchOrchestrator:
    """Оркестратор фиксированного мультиагентного графа."""

    def __init__(
        self,
        context_builder: ContextBuilder,
        llm_factory: Callable[[Role], LLMClient],
        timeout: float = 60,
        factchecker: FactChecker | None = None,
        *,
        active_roles: tuple[Role, ...] = ACTIVE_ROLES,
        prepare_role: Callable[[Role], None] | None = None,
        parallelism: Literal[1, 2] = 1,
        narrative_mode: bool = False,
        narrative_factchecker: NarrativeFactChecker | None = None,
    ):
        self.active_roles = tuple(active_roles)
        if (
            not self.active_roles
            or len(set(self.active_roles)) != len(self.active_roles)
            or not set(self.active_roles).issubset(ACTIVE_ROLES)
        ):
            raise ValueError("Expected distinct supported research roles")

        self.context_builder = context_builder
        self.llm_factory = llm_factory
        self.timeout = timeout
        self.factchecker = factchecker
        self.prepare_role = prepare_role
        self.parallelism = parallelism
        self.narrative_mode = narrative_mode
        self.narrative_factchecker = narrative_factchecker

        builder = StateGraph(ResearchState, context_schema=RolePipeline)

        for role in self.active_roles:
            builder.add_node(
                role,
                self._create_role_node(role),
            )

        builder.add_node(
            "collect",
            self._collect,
        )

        for lane_index in range(self.parallelism):
            lane = self.active_roles[lane_index::self.parallelism]
            if lane:
                builder.add_edge(START, lane[0])
                for previous, following in zip(lane, lane[1:]):
                    builder.add_edge(previous, following)
        builder.add_edge(list(self.active_roles), "collect")
        builder.add_edge("collect", END)

        self.graph = builder.compile()

    def _create_role_node(self, role: Role):

        def run_role(state: ResearchState, runtime: Runtime[RolePipeline]):
            pipeline = runtime.context
            control = pipeline.control
            control.checkpoint()
            registry = ToolRegistry(
                context_builder=self.context_builder,
                request=state["request"],
                role=role,
            )

            started = monotonic()
            if role != "musicologist" and self.active_roles[0] == "musicologist":
                while not pipeline.music_started.wait(0.05):
                    control.checkpoint()
            if control is not None:
                control.publish({
                    "event": "agent_started", "role": role, "elapsed_ms": 0,
                })
            if role == "musicologist":
                pipeline.music_started.set()
            try:
                if self.prepare_role is not None:
                    search_started = monotonic()
                    self.prepare_role(role)
                    control.publish({"event": "source_finished", "role": role, "status": "ok",
                                     "elapsed_ms": round((monotonic() - search_started) * 1000)})
                control.checkpoint()
                llm = self.llm_factory(role)
            except ResearchCancelled:
                raise
            except Exception as error:
                # No model exists yet. Keep this failure local to its branch.
                timed_out = isinstance(error, TimeoutError)
                result = RoleResult(
                    role=role,
                    status="timeout" if timed_out else "error",
                    reason_code="MODEL_INIT_TIMEOUT" if timed_out else "MODEL_INIT_ERROR",
                )
                execution = AgentExecution(
                    result=result,
                    trace=({
                        "event": "agent_finished",
                        "mode": "uninitialized",
                        "role": role,
                        "elapsed_ms": round((monotonic() - started) * 1000),
                        "status": result.status,
                        "reason": result.reason_code,
                    },),
                    model_calls=0,
                    tool_calls=0,
                )
                if control is not None:
                    control.publish(execution.trace[0])
            else:
                execution = AgentHarness(
                    llm=llm,
                    timeout=self.timeout,
                    narrative_mode=self.narrative_mode,
                ).run(
                    registry, control=control, publish_start=False,
                )

            control.checkpoint()
            pipeline.on_finished(role, execution, round((monotonic() - started) * 1000))
            return {
                "executions": {
                    role: execution,
                }
            }

        return run_role

    def _collect(self, state: ResearchState):
        executions = state["executions"]

        if set(executions) != set(self.active_roles):
            raise RuntimeError("Incomplete graph execution")

        statuses = [
            execution.result.status
            for execution in executions.values()
        ]

        if all(status == "ok" for status in statuses):
            status = "ok"

        elif any(status == "ok" for status in statuses):
            status = "partial"

        elif all(status == "empty" for status in statuses):
            status = "empty"

        else:
            status = "failed"

        return {"status": status}

    @staticmethod
    def _verification_status(checked: list[CheckedClaim]) -> str:
        statuses = [item.verification.status for item in checked]
        if not statuses:
            return "empty"
        if all(status == "ok" for status in statuses):
            return "ok"
        return "partial" if "ok" in statuses else "failed"

    def run(
        self, request: ResearchScope, *, control: RunControl | None = None,
        on_category: Callable[[Role, AgentExecution, list[CheckedClaim], int, int], None] | None = None,
    ) -> ResearchResult:
        control = control if control is not None else RunControl(lambda event: None)
        checked: list[CheckedClaim] = []
        ready = {}
        reviewed_executions = {}
        published_roles = 0
        checker_calls = 0
        tasks = []
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="melodia-factcheck")

        def verify(role, execution, research_ms, previous):
            nonlocal checker_calls, published_roles
            if previous is not None:
                previous.result()
            control.checkpoint()
            started = monotonic()
            batch = []
            if self.narrative_factchecker is not None and execution.result.narrative:
                event = {"role": "factchecker", "category_role": role}
                control.publish({
                    **event,
                    "event": "verification_started",
                    "elapsed_ms": 0,
                })

                registry = ToolRegistry(
                    context_builder=self.context_builder,
                    request=request,
                    role=role,
                )

                from backend.app.agents.narrative_factchecker import (
                    build_judge_messages,
                )

                judge_snapshot = registry.snapshot()
                materials = judge_snapshot.payload_json
                original_narrative = execution.result.narrative
                judge_messages = build_judge_messages(
                    original_narrative,
                    request.model_dump_json(),
                    materials,
                )
                judge_context = {
                    **judge_snapshot.trace_summary(),
                    "checked_claim_role": role,
                    "judge_messages": judge_messages,
                    "original_narrative": original_narrative,
                    "size_bytes": sum(
                        len(message["content"].encode("utf-8"))
                        for message in judge_messages
                    ),
                }

                control.checkpoint()

                control.publish({
                    **event,
                    "event": "model_started",
                    "status": "running",
                    "call": checker_calls + 1,
                    "elapsed_ms": 0,
                })

                model_started_at = monotonic()
                review_calls_before = checker_calls

                review = self.narrative_factchecker.review(
                    narrative=execution.result.narrative,
                    scope=request.model_dump_json(),
                    materials=materials,
                )

                retryable = (
                    review.reason == "MODEL_HTTP_429"
                    or review.reason == "MODEL_HTTP_408"
                    or (review.reason or "").startswith("MODEL_HTTP_5")
                    or review.reason == "MODEL_TRANSPORT"
                )

                delay = review.retry_after
                if delay is None:
                    delay = 2.0 if review.reason == "MODEL_HTTP_429" else 0.5

                remaining = (
                    self.narrative_factchecker.timeout
                    - (monotonic() - model_started_at)
                    - delay
                )

                if retryable and remaining > 0:
                    checker_calls += review.model_calls

                    control.publish({
                        **event,
                        "event": "model_finished",
                        "status": "error",
                        "reason": review.reason,
                        "call": checker_calls,
                        "elapsed_ms": round(
                            (monotonic() - model_started_at) * 1000
                        ),
                        **(
                            review.metrics.trace_fields()
                            if review.metrics else {}
                        ),
                    })

                    if control.cancelled.wait(delay):
                        control.checkpoint()

                    control.checkpoint()

                    remaining = (
                        self.narrative_factchecker.timeout
                        - (monotonic() - model_started_at)
                    )

                    if remaining <= 0:
                        review = replace(
                            review,
                            model_calls=0,
                            metrics=None,
                            reason="MODEL_TIMEOUT",
                        )
                    else:
                        control.publish({
                            **event,
                            "event": "model_started",
                            "status": "running",
                            "call": checker_calls + 1,
                            "elapsed_ms": 0,
                        })

                        model_started_at = monotonic()

                        review = self.narrative_factchecker.review(
                            narrative=execution.result.narrative,
                            scope=request.model_dump_json(),
                            materials=materials,
                            timeout=remaining,
                        )

                control.checkpoint()

                checker_calls += review.model_calls

                control.publish({
                    **event,
                    "event": "model_finished",
                    "status": review.status,
                    "reason": review.reason,
                    "call": checker_calls,
                    "elapsed_ms": round(
                        (monotonic() - model_started_at) * 1000
                    ),
                })

                execution = replace(
                    execution,
                    result=execution.result.model_copy(
                        update={"narrative": review.narrative}
                    ),
                    narrative_review_status=review.status,
                    narrative_review_reason=review.reason,
                    narrative_review_calls=checker_calls - review_calls_before,
                )

                reviewed_executions[role] = execution

                control.publish({
                    **event,
                    "event": "verification_finished",
                    "context": {
                        **judge_context,
                        "reviewed_narrative": review.narrative,
                        "review_status": review.status,
                        "review_reason": review.reason,
                        "review_model_calls": (
                            checker_calls - review_calls_before
                        ),
                    },
                    "status": review.status,
                    "reason": review.reason,
                    "call": checker_calls,
                    "elapsed_ms": round((monotonic() - started) * 1000),
                    **(
                        review.metrics.trace_fields()
                        if review.metrics else {}
                    ),
                })

            elif self.factchecker is not None and execution.result.claims:
                event = {"role": "factchecker", "category_role": role}
                control.publish({**event, "event": "verification_started", "elapsed_ms": 0})
                claims = [draft.model_copy(deep=True) for draft in execution.result.claims]
                check_batch = getattr(self.factchecker, "check_batch", None)
                if callable(check_batch):
                    verdicts = check_batch(request, claims, control=control, call_number=checker_calls + 1)
                else:
                    verdicts = []
                    for claim in claims:
                        control.checkpoint()
                        verdicts.append(self.factchecker.check(
                            request, claim, control=control,
                            call_number=checker_calls + 1 + sum(item.model_calls for item in verdicts),
                        ))
                for claim, verdict in zip(claims, verdicts, strict=True):
                    ref = getattr(verdict, "context_ref", None) or (f"check-{checker_calls + 1}" if verdict.model_calls else None)
                    batch.append(CheckedClaim(claim, verdict, ref))
                    checker_calls += verdict.model_calls
                control.checkpoint()
                control.publish({**event, "event": "verification_preparing", "elapsed_ms": 0})
            verification_ms = round((monotonic() - started) * 1000) if batch or execution.narrative_review_calls else 0
            if self.narrative_mode:
                if on_category is not None:
                    on_category(
                        role, execution, batch,
                        research_ms, verification_ms,
                    )
                checked.extend(batch)
                published_roles += 1
            else:
                ready[role] = (execution, batch, research_ms, verification_ms)
                while published_roles < len(self.active_roles) and self.active_roles[published_roles] in ready:
                    next_role = self.active_roles[published_roles]
                    args = ready.pop(next_role)
                    if on_category is not None:
                        on_category(next_role, *args)
                    checked.extend(args[1])
                    published_roles += 1
            if batch:
                control.publish({**event, "event": "verification_finished", "status": self._verification_status(batch),
                                 "call": checker_calls, "elapsed_ms": verification_ms})

        def queue(role, execution, research_ms):
            if (
                self.factchecker is not None
                or self.narrative_factchecker is not None
                or on_category is not None
            ):
                tasks.append(executor.submit(verify, role, execution, research_ms, tasks[-1] if tasks else None))

        try:
            state = self.graph.invoke(
                {"request": request, "executions": {}}, config={"max_concurrency": self.parallelism},
                context=RolePipeline(control, queue, Event()),
            )
            for task in tasks:
                task.result()
            control.checkpoint()
        finally:
            # Keep the research slot until the active verifier has left the provider.
            executor.shutdown(wait=True, cancel_futures=True)

        executions = {
            role: reviewed_executions.get(role, state["executions"][role])
            for role in self.active_roles
        }

        narrative_statuses = [
            execution.narrative_review_status
            for execution in executions.values()
            if execution.result.narrative
        ]

        if self.narrative_mode:
            if not narrative_statuses:
                verification_status = "empty"
            elif all(s == "model_reviewed" for s in narrative_statuses):
                verification_status = "ok"
            elif "model_reviewed" in narrative_statuses:
                verification_status = "partial"
            else:
                verification_status = "failed"
        else:
            verification_status = (
                self._verification_status(checked)
                if self.factchecker is not None else "not_run"
            )

        return ResearchResult(
            request=request,
            status=state["status"],
            executions=executions,
            verification_status=verification_status,
            checked_claims=checked,
        )
