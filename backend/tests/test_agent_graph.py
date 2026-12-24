import pytest

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import (
    EraRequest,
    Claim,
    RoleResult,
)
from backend.app.agents.graph import (
    ResearchOrchestrator,
    merge_executions,
)
from backend.app.agents.llm import (
    FakeLLM,
    LLMReply,
    ToolCall,
)
from backend.app.agents.tools import ROLE_TOOLS
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.seed import seed_catalog


@pytest.fixture
def builder(tmp_path):
    repository = CatalogRepository(
        str(tmp_path / "catalog.db")
    )

    seed_catalog(
        repository,
        entries=[
            (
                "test-england-1984",
                "ENGLAND",
                1984,
                "Synthetic artist",
                "Synthetic song",
                [
                    (
                        "musicologist",
                        "Synthetic source 1",
                        "https://example.org/music/1",
                        "Synthetic recording evidence for the selected song.",
                    ),
                    (
                        "musicologist",
                        "Synthetic source 2",
                        "https://example.org/music/2",
                        "Synthetic composition evidence for the selected song.",
                    ),
                    (
                        "historian",
                        "Synthetic history",
                        "https://example.org/history/1",
                        "Synthetic historical evidence.",
                    ),
                ],
            ),
        ],
        approved={},
    )

    return ContextBuilder(repository)


@pytest.fixture
def era():
    return EraRequest(
        country_key="ENGLAND",
        year=1984,
    )


def make_replies(role):

    evidence_id = (
        "test-england-1984-E1"
        if role == "musicologist"
        else "test-england-1984-E3"
    )

    result = RoleResult(
        role=role,
        status="ok",
        claims=[
            Claim(
                claim_id=f"claim-{role}",
                role=role,
                text="Synthetic test claim",
                evidence_ids=[evidence_id],
            )
        ],
        recording_ids=(
            ["test-england-1984"]
            if role == "musicologist"
            else []
        ),
    )

    return [
        LLMReply(
            tool_call=ToolCall(
                name=ROLE_TOOLS[role],
                arguments={
                    "country_key": "ENGLAND",
                    "year": 1984,
                },
            )
        ),
        LLMReply(
            content=result.model_dump_json()
        ),
    ]


def test_both_agents_successful(builder, era):
    orchestrator = ResearchOrchestrator(
        active_roles=("musicologist", "historian"),
        context_builder=builder,
        llm_factory=lambda role: FakeLLM(
            make_replies(role)
        ),
    )

    result = orchestrator.run(era)

    assert result.status == "ok"

    assert set(result.executions) == {
        "musicologist",
        "historian",
    }

    assert result.model_calls == 4
    assert result.tool_calls == 2


def test_partial_failure(builder, era):

    def factory(role):
        if role == "historian":
            return FakeLLM([])

        return FakeLLM(make_replies(role))

    orchestrator = ResearchOrchestrator(
        active_roles=("musicologist", "historian"),
        context_builder=builder,
        llm_factory=factory,
    )

    result = orchestrator.run(era)

    assert result.status == "partial"

    assert (
        result.executions["musicologist"].result.status
        == "ok"
    )

    assert (
        result.executions["historian"].result.reason_code
        == "MODEL_ERROR"
    )

    assert (
        result.executions["musicologist"].result.recording_ids
        == ["test-england-1984"]
    )


def test_agents_finish_before_next_subject_starts(builder, era):

    from backend.app.agents.observability import RunControl

    trace = []

    orchestrator = ResearchOrchestrator(
        active_roles=("musicologist", "historian"),
        context_builder=builder,
        llm_factory=lambda role: FakeLLM(
            make_replies(role)
        ),
    )

    result = orchestrator.run(
        era,
        control=RunControl(trace.append),
    )

    assert [
        (event["event"], event["role"])
        for event in trace
        if event["event"] in {"agent_started", "agent_finished"}
    ] == [
        ("agent_started", "musicologist"),
        ("agent_finished", "musicologist"),
        ("agent_started", "historian"),
        ("agent_finished", "historian"),
    ]

    assert result.status == "ok"
    assert result.model_calls == 4


def test_roles_remain_isolated(builder, era):
    orchestrator = ResearchOrchestrator(
        active_roles=("musicologist", "historian"),
        context_builder=builder,
        llm_factory=lambda role: FakeLLM(
            make_replies(role)
        ),
    )

    result = orchestrator.run(era)

    music = result.executions["musicologist"].result
    history = result.executions["historian"].result

    assert music.claims[0].evidence_ids == [
        "test-england-1984-E1"
    ]

    assert history.claims[0].evidence_ids == [
        "test-england-1984-E3"
    ]

    assert history.recording_ids == []


def test_all_agents_failed(builder, era):
    orchestrator = ResearchOrchestrator(
        active_roles=("musicologist", "historian"),
        context_builder=builder,
        llm_factory=lambda role: FakeLLM([]),
    )

    result = orchestrator.run(era)

    assert result.status == "failed"

    assert all(
        execution.result.status == "error"
        for execution in result.executions.values()
    )


def test_conflicting_results():
    with pytest.raises(ValueError):
        merge_executions(
            {"musicologist": "first"},
            {"musicologist": "second"},
        )