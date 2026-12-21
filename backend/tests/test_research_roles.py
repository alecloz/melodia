"""Role contracts on a disposable SQLite catalog with scripted model replies."""

import json

import pytest

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import EraRequest
from backend.app.agents.llm import FakeLLM, LLMReply, ToolCall
from backend.app.agents.runtime import AgentHarness
from backend.app.agents.tools import ToolRegistry
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.seed import seed_catalog


ERA = EraRequest(country_key="ENGLAND", year=1975)
CASES = {
    "cultural_expert": ("search_culture", "4", "bfi.org.uk", "The Who", "фильмы"),
    "economist": ("search_economy", "5", "ons.gov.uk", "24,2%", "цены"),
    "political_scientist": (
        "search_politics", "6", "researchbriefings.files.parliament.uk", "68,7%", "международные отношения"
    ),
}


@pytest.fixture(scope="module")
def builder(tmp_path_factory):
    repo = CatalogRepository(str(tmp_path_factory.mktemp("roles") / "catalog.db"))
    seed_catalog(repo)
    seed_catalog(repo)
    return ContextBuilder(repo)


@pytest.fixture(params=CASES)
def registry(request, builder):
    return ToolRegistry(builder, ERA, request.param)


def search(registry, **changes):
    return LLMReply(tool_call=ToolCall(
        CASES[registry.role][0], {**registry.request.model_dump(), **changes}
    ))


def test_grounded_role(registry):
    role = registry.role
    tool, index, domain, fact, topic = CASES[role]
    eid = f"queen-1975-E{index}"
    source = registry.context_builder.repository.get_source(f"queen-1975-S{index}")
    assert source.title and source.url.host in (domain, "www." + domain)

    observed = []
    fragment = registry.context_builder.repository.find_evidence(ERA, role)[0].fragment
    assert fact in fragment

    class InspectModel(FakeLLM):
        def complete(self, messages, tools, **kwargs):
            observed.append((list(messages), tools))
            return super().complete(messages, tools, **kwargs)

    answer = LLMReply(content=json.dumps({
        "role": role, "status": "ok", "recording_ids": [],
        "claims": [{"role": role, "claim_id": "C1", "text": fragment, "evidence_ids": [eid]}],
    }))
    model = InspectModel([search(registry), answer])
    run = AgentHarness(model).run(registry)
    for messages, tools in observed:
        assert [item["name"] for item in tools] == [tool]
        assert topic in messages[0]["content"]
        assert json.loads(messages[1]["content"]) == ERA.model_dump()
    data = json.loads(observed[1][0][-1]["content"])
    assert data["role"] == role and data["recordings"] == []
    material, = data["evidence"]
    assert material["role"] == role and material["evidence_id"] == eid
    assert material["source_id"] == source.source_id and material["fragment"] == fragment
    assert material["country_key"] == ERA.country_key and material["year"] == ERA.year
    assert run.result.status == "ok" and run.result.recording_ids == []
    assert run.result.claims[0].evidence_ids == [eid]
    assert run.model_calls == model.calls == 2 and run.tool_calls == 1
    assert all(event["role"] == role for event in run.trace)
    event, = [e for e in run.trace if e["event"] == "tool_finished"]
    assert event["tool"] == tool and event["context"]["selected_evidence_ids"] == [eid]
    assert fact not in str(run.trace)


@pytest.mark.parametrize("changes,code", [
    ({"year": "1975"}, "INVALID_ARGUMENTS"),
    ({"country_key": "US"}, "SCOPE_VIOLATION"),
    ({"year": 1976}, "SCOPE_VIOLATION"),
    ({"role": "historian"}, "INVALID_ARGUMENTS"),
])
def test_bad_arguments(registry, changes, code):
    run = AgentHarness(FakeLLM([search(registry, **changes)])).run(registry)
    assert run.result.reason_code == code and not run.result.claims


def test_denied_tool(registry):
    call = ToolCall("search_catalog", ERA.model_dump())
    run = AgentHarness(FakeLLM([LLMReply(tool_call=call)])).run(registry)
    assert run.result.reason_code == "TOOL_DENIED"
    assert run.model_calls == run.tool_calls == 1


@pytest.mark.parametrize("country,year", [("US", 1975), ("ENGLAND", 1976)])
def test_empty_scope(registry, country, year):
    scoped = ToolRegistry(registry.context_builder, EraRequest(country_key=country, year=year),
                          registry.role)
    assert not scoped.invoke(scoped.allowed_tool, scoped.request.model_dump()).selected_evidence_ids
    reply = LLMReply(content=json.dumps({
        "role": scoped.role, "status": "empty", "reason_code": "no data",
    }))
    run = AgentHarness(FakeLLM([search(scoped), reply])).run(scoped)
    assert run.result.status == "empty" and run.result.reason_code == "NO_FINDINGS"
    assert not run.result.claims and not run.result.recording_ids


@pytest.mark.parametrize("fault,reason", [
    ("schema", "INVALID_OUTPUT"),
    ("invented", "UNKNOWN_EVIDENCE"),
    ("other_role", "UNKNOWN_EVIDENCE"),
    ("recordings", "UNKNOWN_RECORDING"),
    ("claim_recording", "UNKNOWN_RECORDING"),
])
def test_invalid_result(registry, fault, reason):
    role = registry.role
    claim = {"role": role, "claim_id": "C1", "text": "Synthetic claim",
             "evidence_ids": ["queen-1975-E" + CASES[role][1]]}
    data = {"role": role, "status": "ok", "claims": [claim]}
    if fault == "schema":
        del claim["text"]
    elif fault == "invented":
        claim["evidence_ids"] = ["missing"]
    elif fault == "other_role":
        claim["evidence_ids"] = ["queen-1975-E3"]
    elif fault == "recordings":
        data["recording_ids"] = ["queen-1975"]
    else:
        claim["recording_id"] = "queen-1975"
    run = AgentHarness(FakeLLM([search(registry), LLMReply(content=json.dumps(data))])).run(registry)
    assert run.result.status == "invalid" and run.result.reason_code == reason
    assert not run.result.claims and not run.result.recording_ids


@pytest.mark.parametrize("exception,reason", [
    (TimeoutError, "MODEL_TIMEOUT"), (RuntimeError, "MODEL_ERROR"),
])
def test_model_exception(registry, exception, reason):
    class BrokenModel(FakeLLM):
        def complete(self, **kwargs):
            raise exception("private diagnostics")

    run = AgentHarness(BrokenModel([])).run(registry)
    assert run.result.reason_code == reason
    assert run.model_calls == 1 and run.tool_calls == 0
    assert "private diagnostics" not in str(run.trace)


@pytest.mark.parametrize("limit,reason,calls", [
    ({"max_model_calls": 1}, "MODEL_CALL_LIMIT", 1),
    ({"max_tool_calls": 1}, "TOOL_LIMIT", 2),
])
def test_role_budgets(registry, limit, reason, calls):
    model = FakeLLM([search(registry), search(registry)])
    run = AgentHarness(model, **limit).run(registry)
    assert run.result.status == "denied" and run.result.reason_code == reason
    assert run.model_calls == model.calls == calls and run.tool_calls == 1
