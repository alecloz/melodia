from dataclasses import dataclass, field
from time import monotonic
from typing import Annotated, Callable, Literal, TypedDict

from langgraph.graph import StateGraph, START, END
from langgraph.runtime import Runtime

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import Claim, ResearchScope, Role, RoleResult, Verdict
from backend.app.agents.factchecker import (
    FactChecker,
    VerificationResult,
)
from backend.app.agents.llm import LLMClient
from backend.app.agents.observability import RunControl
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

    def __init__(
        self,
        claim: Claim,
        verification: VerificationResult,
    ):
        # Храним неизменяемые значения, а наружу возвращаем копии.
        # frozen=True сам по себе не защищает вложенные модели и списки.
        object.__setattr__(self, "_claim_json", claim.model_dump_json())
        object.__setattr__(self, "_verdict_json", verification.verdict.model_dump_json())
        object.__setattr__(self, "_status", verification.status)
        object.__setattr__(self, "_reason_code", verification.reason_code)
        object.__setattr__(self, "_model_calls", verification.model_calls)
        object.__setattr__(self, "_context_size_bytes", verification.context_size_bytes)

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
        )

    @property
    def publishable(self) -> bool:
        claim = self.claim
        verification = self.verification
        verdict = verification.verdict

        return (
            verification.status == "ok"
            and verdict.status == "supported"
            and verdict.claim_id == claim.claim_id
            and bool(verdict.evidence_ids)
            and set(verdict.evidence_ids).issubset(claim.evidence_ids)
        )


class ResearchState(TypedDict, total=False):
    """Общее состояние графа исследования."""

    request: ResearchScope

    executions: Annotated[
        dict[str, AgentExecution],
        merge_executions,
    ]

    status: str
    verification_status: str
    checked_claims: list[CheckedClaim]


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

        builder = StateGraph(ResearchState, context_schema=RunControl)

        for role in self.active_roles:
            builder.add_node(
                role,
                self._create_role_node(role),
            )

            builder.add_edge(START, role)

        builder.add_node(
            "collect",
            self._collect,
        )

        builder.add_edge(
            list(self.active_roles),
            "collect",
        )

        builder.add_node(
            "verify",
            self._verify,
        )

        builder.add_edge("collect", "verify")
        builder.add_edge("verify", END)

        self.graph = builder.compile()

    def _create_role_node(self, role: Role):

        def run_role(state: ResearchState, runtime: Runtime[RunControl]):
            control = runtime.context
            if control is not None:
                control.checkpoint()
            registry = ToolRegistry(
                context_builder=self.context_builder,
                request=state["request"],
                role=role,
            )

            started = monotonic()
            if control is not None:
                control.publish({
                    "event": "agent_started", "role": role, "elapsed_ms": 0,
                })
            try:
                llm = self.llm_factory(role)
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
                execution = AgentHarness(llm=llm, timeout=self.timeout).run(
                    registry, control=control, publish_start=False,
                )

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

    def _verify(self, state: ResearchState, runtime: Runtime[RunControl]):
        """Проверяет утверждения после завершения всех ветвей."""

        if self.factchecker is None:
            return {
                "verification_status": "not_run",
                "checked_claims": [],
            }

        control = runtime.context
        started = monotonic()
        if control is not None:
            control.checkpoint()
            control.publish({
                "event": "verification_started", "role": "factchecker", "elapsed_ms": 0,
            })
        checked = []
        model_calls = 0

        for role in self.active_roles:
            result = state["executions"][role].result

            if result.status != "ok":
                continue

            for draft in result.claims:
                if control is not None:
                    control.checkpoint()
                claim = draft.model_copy(deep=True)
                verification = self.factchecker.check(
                    state["request"],
                    claim,
                    control=control,
                    call_number=model_calls + 1,
                )
                model_calls += verification.model_calls

                checked.append(
                    CheckedClaim(
                        claim=claim,
                        verification=verification,
                    )
                )

        statuses = [
            item.verification.status
            for item in checked
        ]

        if not statuses:
            status = "empty"

        elif all(value == "ok" for value in statuses):
            status = "ok"

        elif any(value == "ok" for value in statuses):
            status = "partial"

        else:
            status = "failed"

        if control is not None:
            control.publish({
                "event": "verification_finished",
                "role": "factchecker",
                "status": status,
                "call": model_calls,
                "elapsed_ms": round((monotonic() - started) * 1000),
            })
        return {
            "verification_status": status,
            "checked_claims": checked,
        }

    def run(self, request: ResearchScope, *, control: RunControl | None = None) -> ResearchResult:

        state = self.graph.invoke(
            {
                "request": request,
                "executions": {},
            },
            config={
                "max_concurrency": len(self.active_roles),
            },
            context=control,
        )

        executions = {
            role: state["executions"][role]
            for role in self.active_roles
        }

        return ResearchResult(
            request=request,
            status=state["status"],
            executions=executions,
            verification_status=state["verification_status"],
            checked_claims=state["checked_claims"],
        )
