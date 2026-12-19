"""Integration tests with real seed data and synthetic model replies."""

import json
from threading import Barrier, Event, Lock
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.app.agents.concurrency import GIGACHAT_LIMITER
from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import EraRequest
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.gigachat_client import GigaChatLLM
from backend.app.agents.graph import ResearchOrchestrator
from backend.app.agents.llm import FakeLLM, LLMReply, ToolCall
from backend.app.agents.tools import ROLE_TOOLS
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.seed import seed_catalog
from backend.live_research import summary


ERA = EraRequest(country_key="ENGLAND", year=1975)
IDS = {
    "musicologist": "queen-1975-E1",
    "historian": "queen-1975-E3",
    "cultural_expert": "queen-1975-E4",
    "economist": "queen-1975-E5",
    "political_scientist": "queen-1975-E6",
}


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    repository = CatalogRepository(str(tmp_path_factory.mktemp("graph") / "catalog.db"))
    seed_catalog(repository)
    return repository


def replies(role, era=ERA, ids=IDS, recording="queen-1975"):
    return [
        LLMReply(tool_call=ToolCall(ROLE_TOOLS[role], era.model_dump())),
        LLMReply(content=json.dumps({
            "role": role, "status": "ok",
            "claims": [{"role": role, "claim_id": "C1", "text": "Synthetic claim",
                        "evidence_ids": [ids[role]]}],
            "recording_ids": [recording] if role == "musicologist" else [],
        })),
    ]


def verdict(role, status="supported", ids=IDS):
    return LLMReply(tool_call=ToolCall("submit_verdict", {
        "claim_id": "C1", "status": status, "reason": "Synthetic judgment",
        "evidence_ids": [ids[role]],
    }))


def test_default_parallel_graph(repo):
    barrier = Barrier(len(IDS), timeout=5)

    class ParallelModel(FakeLLM):
        def complete(self, **kwargs):
            if not self.calls:
                barrier.wait()
            return super().complete(**kwargs)

    judge = FakeLLM([verdict(role) for role in IDS])
    result = ResearchOrchestrator(
        ContextBuilder(repo), lambda role: ParallelModel(replies(role)),
        factchecker=FactChecker(repo, judge),
    ).run(ERA)
    assert result.status == result.verification_status == "ok"
    assert list(result.executions) == list(IDS)
    assert result.tool_calls == len(IDS)
    assert result.research_model_calls == 2 * len(IDS)
    assert result.verification_model_calls == judge.calls == len(IDS)
    assert result.model_calls == 3 * len(IDS)
    assert [item.claim.role for item in result.checked_claims] == list(IDS)
    assert [(c.role, c.evidence_ids) for c in result.published_claims] == [
        (role, [eid]) for role, eid in IDS.items()
    ]


@pytest.mark.parametrize("roles", [(), ("economist", "economist"), ("factchecker",)])
def test_invalid_configuration(repo, roles):
    with pytest.raises(ValueError):
        ResearchOrchestrator(ContextBuilder(repo), lambda role: FakeLLM([]), active_roles=roles)


@pytest.mark.parametrize("failure,reason,calls", [
    ("model", "MODEL_ERROR", 1),
    ("factory", "MODEL_INIT_ERROR", 0),
    ("factory_timeout", "MODEL_INIT_TIMEOUT", 0),
    ("timeout", "MODEL_TIMEOUT", 1),
])
def test_branch_failure_keeps_other_claims(repo, failure, reason, calls):
    class SlowModel(FakeLLM):
        def complete(self, **kwargs):
            raise TimeoutError

    def factory(role):
        if role != "economist":
            return FakeLLM(replies(role))
        if failure == "factory":
            raise RuntimeError("private diagnostic")
        if failure == "factory_timeout":
            raise TimeoutError
        return SlowModel([]) if failure == "timeout" else FakeLLM([])

    remaining = [role for role in IDS if role != "economist"]
    judge = FakeLLM([verdict(role) for role in remaining])
    result = ResearchOrchestrator(
        ContextBuilder(repo), factory, factchecker=FactChecker(repo, judge)
    ).run(ERA)
    assert result.status == "partial" and result.verification_status == "ok"
    assert len(result.executions) == 5
    failed = result.executions["economist"]
    assert failed.result.reason_code == reason
    assert failed.trace[-1]["reason"] == reason
    assert "private diagnostic" not in str(failed)
    assert [claim.role for claim in result.published_claims] == remaining
    assert result.tool_calls == judge.calls == 4
    assert result.model_calls == 12 + calls


def test_publication_gate(repo):
    judge = FakeLLM([
        verdict("musicologist"), verdict("historian"),
        verdict("cultural_expert", "insufficient"),
        verdict("economist", "contradicted"),
        verdict("historian"),  # Invalid support for the political claim.
    ])
    result = ResearchOrchestrator(
        ContextBuilder(repo), lambda role: FakeLLM(replies(role)),
        factchecker=FactChecker(repo, judge),
    ).run(ERA)
    assert result.status == "ok" and result.verification_status == "partial"
    assert [item.publishable for item in result.checked_claims] == [True, True, False, False, False]
    assert result.checked_claims[-1].verification.reason_code == "INVALID_EVIDENCE_REFERENCE"
    assert [claim.role for claim in result.published_claims] == ["musicologist", "historian"]
    assert result.model_calls == 15
    report = summary(result, 1.25)
    assert report["generated"] == report["checked"] == 5
    assert report["published"] == 2 and report["blocked"] == 3
    assert report["total_model_calls"] == 15 and report["search_calls"] == 5


def test_partial_catalog_preserves_results(repo):
    era = EraRequest(country_key="US", year=1982)
    supported = {"musicologist": "jackson-1982-E1", "historian": "jackson-1982-E3"}

    def factory(role):
        if role in supported:
            return FakeLLM(replies(role, era, supported, "jackson-1982"))
        answer = {"role": role, "status": "empty", "reason_code": "no data"}
        return FakeLLM([
            LLMReply(tool_call=ToolCall(ROLE_TOOLS[role], era.model_dump())),
            LLMReply(content=json.dumps(answer)),
        ])

    judge = FakeLLM([verdict(role, ids=supported) for role in supported])
    result = ResearchOrchestrator(
        ContextBuilder(repo), factory, factchecker=FactChecker(repo, judge)
    ).run(era)
    assert result.status == "partial" and result.verification_status == "ok"
    assert [c.role for c in result.published_claims] == list(supported)
    assert result.model_calls == 12 and result.tool_calls == 5
    for role in IDS.keys() - supported.keys():
        assert result.executions[role].result.status == "empty"


def test_empty_graph(repo):
    era = EraRequest(country_key="RU", year=1960)

    def factory(role):
        return FakeLLM([
            LLMReply(tool_call=ToolCall(ROLE_TOOLS[role], era.model_dump())),
            LLMReply(content=json.dumps({"role": role, "status": "empty", "reason_code": "none"})),
        ])

    result = ResearchOrchestrator(
        ContextBuilder(repo), factory, factchecker=FactChecker(repo, FakeLLM([]))
    ).run(era)
    assert result.status == result.verification_status == "empty"
    assert set(result.executions) == set(IDS)
    assert result.model_calls == 10 and result.tool_calls == 5
    assert not result.checked_claims and not result.published_claims


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_full_graph_serializes_sdk_requests(sdk, repo, monkeypatch, tmp_path):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "synthetic-test-credential")
    bundle = tmp_path / "fake-ca.pem"
    bundle.touch()
    adapter = GigaChatLLM(ca_bundle_file=str(bundle))
    barrier = Barrier(5, timeout=5)
    lock = Lock()
    active = peak = 0

    def chat(payload):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(active, peak)
        try:
            Event().wait(0.01)
            tool = payload.functions[0].name
            if tool == "submit_verdict":
                role = json.loads(payload.messages[1].content)["claim"]["role"]
                call = verdict(role).tool_call
            elif len(payload.functions) == 1:
                call = ToolCall(tool, ERA.model_dump())
            else:
                role = json.loads(payload.messages[-2].content)["role"]
                call = ToolCall("submit_result", json.loads(replies(role)[1].content))
            message = SimpleNamespace(content="", function_call=call)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])
        finally:
            with lock:
                active -= 1

    def factory(role):
        barrier.wait()
        return adapter

    sdk.return_value.__enter__.return_value.chat.side_effect = chat
    result = ResearchOrchestrator(
        ContextBuilder(repo), factory, factchecker=FactChecker(repo, adapter)
    ).run(ERA)
    assert peak == GIGACHAT_LIMITER.max_concurrent == 1
    assert result.model_calls == sdk.call_count == 15
    assert len(result.published_claims) == 5
    assert all(call.kwargs["verify_ssl_certs"] is True for call in sdk.call_args_list)
