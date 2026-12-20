import pytest

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import (
    EraRequest,
    Claim,
    RoleResult,
)

from backend.app.agents.llm import (
    FakeLLM,
    LLMReply,
    ModelCallError,
    ToolCall,
)

from backend.app.agents.runtime import AgentHarness
from backend.app.agents.tools import ToolRegistry
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.seed import seed_catalog


@pytest.fixture
def registry(tmp_path):
    repository = CatalogRepository(
        str(tmp_path / "catalog.db")
    )

    seed_catalog(repository)

    return ToolRegistry(
        context_builder=ContextBuilder(repository),
        request=EraRequest(
            country_key="ENGLAND",
            year=1975,
        ),
        role="musicologist",
    )


def tool_reply(name="search_catalog"):
    return LLMReply(
        tool_call=ToolCall(
            name=name,
            arguments={
                "country_key": "ENGLAND",
                "year": 1975,
            },
        )
    )


def answer_reply(evidence_id="queen-1975-E1"):
    result = RoleResult(
        role="musicologist",
        status="ok",
        claims=[
            Claim(
                claim_id="C1",
                role="musicologist",
                text="Synthetic test claim",
                evidence_ids=[evidence_id],
            )
        ],
        recording_ids=["queen-1975"],
    )

    return LLMReply(
        content=result.model_dump_json()
    )


def test_successful_execution(registry):
    llm = FakeLLM([
        tool_reply(),
        answer_reply(),
    ])

    execution = AgentHarness(llm).run(registry)

    assert execution.result.status == "ok"
    assert execution.model_calls == 2
    assert execution.tool_calls == 1
    assert execution.trace[-1]["event"] == "agent_finished"


def test_unknown_evidence(registry):
    llm = FakeLLM([
        tool_reply(),
        answer_reply("NONEXISTENT"),
    ])

    execution = AgentHarness(llm).run(registry)

    assert execution.result.status == "invalid"
    assert execution.result.reason_code == "UNKNOWN_EVIDENCE"
    assert execution.result.claims == []


def test_repair_revalidates_exact_references_and_does_not_guess_a_replacement(registry):
    llm = FakeLLM([tool_reply(), answer_reply("other-role"), answer_reply("still-invalid")])
    llm.supports_result_repair = True
    execution = AgentHarness(llm).run(registry)
    assert execution.model_calls == 3 and execution.tool_calls == 1
    assert execution.result.reason_code == "UNKNOWN_EVIDENCE" and execution.result.claims == []

    llm = FakeLLM([tool_reply(), answer_reply("typo"), answer_reply()])
    llm.supports_result_repair = True
    execution = AgentHarness(llm).run(registry)
    assert execution.model_calls == 3 and execution.result.status == "ok"
    assert execution.result.claims[0].evidence_ids == ["queen-1975-E1"]


def test_transient_failure_has_one_retry_within_the_original_call_budget(registry):
    class Transient(FakeLLM):
        failures = 0

        def complete(self, *args, **kwargs):
            if self.failures < 1:
                self.failures += 1
                raise ModelCallError("MODEL_HTTP_503", retry_after=0)
            return super().complete(*args, **kwargs)

    execution = AgentHarness(Transient([tool_reply(), answer_reply()]), max_model_calls=3).run(registry)
    assert execution.model_calls == 3 and execution.result.status == "ok"
    assert execution.trace[2]["reason"] == "MODEL_HTTP_503"

    execution = AgentHarness(Transient([]), max_model_calls=1).run(registry)
    assert execution.model_calls == 1 and execution.result.reason_code == "MODEL_HTTP_503"


def test_response_without_tool(registry):
    llm = FakeLLM([answer_reply()])

    execution = AgentHarness(llm).run(registry)

    assert execution.result.reason_code == "TOOL_NOT_CALLED"


def test_forbidden_tool(registry):
    llm = FakeLLM([
        tool_reply("execute_sql"),
    ])

    execution = AgentHarness(llm).run(registry)

    assert execution.result.status == "denied"
    assert execution.result.reason_code == "TOOL_DENIED"


def test_invalid_output(registry):
    llm = FakeLLM([
        tool_reply(),
        LLMReply(content="not JSON"),
    ])

    execution = AgentHarness(llm).run(registry)

    assert execution.result.reason_code == "INVALID_OUTPUT"


def test_model_call_limit(registry):
    llm = FakeLLM([
        tool_reply(),
        answer_reply(),
    ])

    execution = AgentHarness(
        llm,
        max_model_calls=1,
    ).run(registry)

    assert execution.result.reason_code == "MODEL_CALL_LIMIT"
    assert llm.calls == 1


def test_tool_call_limit(registry):
    llm = FakeLLM([
        tool_reply(),
        tool_reply(),
    ])

    execution = AgentHarness(
        llm,
        max_tool_calls=1,
    ).run(registry)

    assert execution.result.reason_code == "TOOL_LIMIT"
    assert execution.tool_calls == 1


def test_model_failure(registry):
    llm = FakeLLM([])

    execution = AgentHarness(llm).run(registry)

    assert execution.result.status == "error"
    assert execution.result.reason_code == "MODEL_ERROR"


def test_trace_does_not_contain_claim_text(registry):
    llm = FakeLLM([
        tool_reply(),
        answer_reply(),
    ])

    execution = AgentHarness(llm).run(registry)

    assert "Synthetic test claim" not in str(execution.trace)
    assert "payload_json" not in str(execution.trace)
