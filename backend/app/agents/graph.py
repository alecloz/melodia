from dataclasses import dataclass, field
from typing import Annotated, Callable, TypedDict

from langgraph.graph import StateGraph, START, END

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import Claim, EraRequest, Role
from backend.app.agents.factchecker import (
    FactChecker,
    VerificationResult,
)
from backend.app.agents.llm import LLMClient
from backend.app.agents.runtime import (
    AgentHarness,
    AgentExecution,
)
from backend.app.agents.tools import ToolRegistry


ACTIVE_ROLES = (
    "musicologist",
    "historian",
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


@dataclass(frozen=True)
class CheckedClaim:
    """Связывает исходное утверждение с его проверкой."""

    claim: Claim
    verification: VerificationResult

    @property
    def publishable(self) -> bool:
        verdict = self.verification.verdict

        return (
            self.verification.status == "ok"
            and verdict.status == "supported"
            and verdict.claim_id == self.claim.claim_id
            and bool(verdict.evidence_ids)
            and set(verdict.evidence_ids).issubset(
                self.claim.evidence_ids
            )
        )


class ResearchState(TypedDict, total=False):
    """Общее состояние графа исследования."""

    request: EraRequest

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

    request: EraRequest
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
    ):
        self.context_builder = context_builder
        self.llm_factory = llm_factory
        self.timeout = timeout
        self.factchecker = factchecker

        builder = StateGraph(ResearchState)

        for role in ACTIVE_ROLES:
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
            list(ACTIVE_ROLES),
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

        def run_role(state: ResearchState):
            registry = ToolRegistry(
                context_builder=self.context_builder,
                request=state["request"],
                role=role,
            )

            harness = AgentHarness(
                llm=self.llm_factory(role),
                timeout=self.timeout,
            )

            execution = harness.run(registry)

            return {
                "executions": {
                    role: execution,
                }
            }

        return run_role

    @staticmethod
    def _collect(state: ResearchState):
        executions = state["executions"]

        if set(executions) != set(ACTIVE_ROLES):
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

    def _verify(self, state: ResearchState):
        """Проверяет утверждения после завершения всех ветвей."""

        if self.factchecker is None:
            return {
                "verification_status": "not_run",
                "checked_claims": [],
            }

        checked = []

        for role in ACTIVE_ROLES:
            result = state["executions"][role].result

            if result.status != "ok":
                continue

            for claim in result.claims:
                verification = self.factchecker.check(
                    state["request"],
                    claim,
                )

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

        return {
            "verification_status": status,
            "checked_claims": checked,
        }

    def run(self, request: EraRequest) -> ResearchResult:

        state = self.graph.invoke(
            {
                "request": request,
                "executions": {},
            },
            config={
                "max_concurrency": 2,
            },
        )

        executions = {
            role: state["executions"][role]
            for role in ACTIVE_ROLES
        }

        return ResearchResult(
            request=request,
            status=state["status"],
            executions=executions,
            verification_status=state["verification_status"],
            checked_claims=state["checked_claims"],
        )