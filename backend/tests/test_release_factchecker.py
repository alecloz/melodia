"""Balanced release policy. Exercise real request handling, cache and SDK serialization offline."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.app.agents.factchecker import FactChecker
from backend.app.agents.gigachat_client import GigaChatLLM
from backend.app.agents.graph import CheckedClaim
from backend.app.agents.llm import LLMReply, ToolCall
from backend.tests.test_evidence_repair import ERA, checker, claim
from backend.tests.test_research_context_reuse import FixtureModel, selection, stream, workflow


TEXT = "В 1988 году открылась выставка современного искусства."


def verify(rows, fragment=TEXT):
    items = [claim("historian", TEXT, str(i)) for i in range(1, 4)]
    judge = checker("historian", fragment, rows)
    results = judge.check_batch(ERA, items)
    assert judge.llm.calls == 1
    return [CheckedClaim(c, r) for c, r in zip(items, results, strict=True)]


@pytest.mark.parametrize("mode", ["balanced", "strict"])
def test_t1_minimal_response_to_publication(workflow, monkeypatch, mode):
    monkeypatch.setenv("FACTCHECK_MODE", mode)
    client, _, _, _ = workflow
    result, _ = stream(client, selection())
    assert result["verified_claims"] == result["formed_claims"] == len(result["published_claims"]) == 5
    assert result["technical_errors"] == result["blocked_claims"] == 0
    assert all(c["publication_status"] == "verified" and c["sources"][0]["source"]["url"]
               for c in result["published_claims"])
    assert all(c["verdict_evidence_ids"] == c["cited_evidence_ids"] for c in result["factchecks"])


def test_t2_opposed_and_insufficient_blocked(monkeypatch):
    monkeypatch.delenv("FACTCHECK_MODE", raising=False)
    results = verify([{"id": 3, "verdict": "SUPPORTED"}, {"id": 1, "verdict": "CONTRADICTED"},
                      {"id": 2, "verdict": "INSUFFICIENT"}])
    assert [r.publication_status for r in results] == ["blocked", "blocked", "verified"]
    assert results[0].verification.verdict.status == "contradicted"


@pytest.mark.parametrize("bad,code", [
    ({"id": 9, "verdict": "SUPPORTED"}, "CLAIM_ID_MISMATCH"),
    ({"id": "2", "verdict": "SUPPORTED"}, "INVALID_RESPONSE"),
    ({"id": 2, "verdict": "UNKNOWN"}, "INVALID_RESPONSE"),
    ({"id": 2}, "INVALID_RESPONSE"),
])
def test_t3_t5_isolate_one_bad_item(monkeypatch, bad, code):
    monkeypatch.delenv("FACTCHECK_MODE", raising=False)
    rows = [{"id": 3, "verdict": "SUPPORTED"}, bad, {"id": 1, "verdict": "SUPPORTED"}]
    results = verify(rows)
    assert [r.publication_status for r in results] == ["verified", "source_linked", "verified"]
    assert results[1].verification.reason_code == code
    monkeypatch.setenv("FACTCHECK_MODE", "strict")
    assert [r.publication_status for r in verify(rows)] == ["verified", "blocked", "verified"]


def test_t4_missing_source():
    model = checker("historian", TEXT, [])
    model.repository.get_source = lambda _: None
    item = claim("historian", TEXT)
    result = model.check(ERA, item)
    assert result.reason_code == "SOURCE_MISSING" and model.llm.calls == 0
    assert not CheckedClaim(item, result).publishable


@pytest.mark.parametrize("negative", ["CONTRADICTED", "INSUFFICIENT"])
def test_duplicate_cannot_reverse_a_negative_verdict(negative, monkeypatch):
    monkeypatch.setenv("FACTCHECK_MODE", "balanced")
    results = verify([{"id": 1, "verdict": negative}, {"id": 1, "verdict": "SUPPORTED"}])
    assert results[0].publication_status == "blocked"
    assert results[0].verification.verdict.status == negative.lower()


def test_technical_fallback_does_not_invert_negation(monkeypatch):
    monkeypatch.setenv("FACTCHECK_MODE", "balanced")
    source = TEXT.replace("открылась", "не открылась")
    results = verify([], source)
    assert all(r.verification.linked_text == source for r in results)


@pytest.mark.parametrize("failure,code", [(TimeoutError, "LLM_TIMEOUT"), (RuntimeError, "LLM_UNAVAILABLE"),
                                         (None, "INVALID_RESPONSE")])
def test_t6_t8_t9_t10_degradation_cache_and_isolation(workflow, monkeypatch, failure, code):
    client, calls, _, _ = workflow
    original = FixtureModel.complete

    def unavailable(self, messages, tools, **kwargs):
        if self.role == "factchecker":
            self.calls.append(self.role)
            if failure:
                raise failure()
            return LLMReply(content="{")
        return original(self, messages, tools, **kwargs)

    monkeypatch.setattr(FixtureModel, "complete", unavailable)
    monkeypatch.setenv("FACTCHECK_MODE", "balanced")
    first, _ = stream(client, selection())
    assert first["technical_errors"] == first["source_linked_claims"] == 5
    assert first["timing"]["ttfvr_ms"] is None
    assert first["verified_claims"] == first["blocked_claims"] == 0
    assert all(row["diagnostic_code"] == code for row in first["factchecks"])
    before = len(calls)
    cached, _ = stream(client, selection())
    assert len(calls) == before and cached["model_calls"] == 0
    assert cached["source_linked_claims"] == 5 and cached["verified_claims"] == 0
    assert all(row["origin"] == "cache" and row["publication_status"] == "source_linked"
               for row in cached["published_claims"])
    monkeypatch.setenv("FACTCHECK_MODE", "strict")
    strict, _ = stream(client, selection())
    assert not strict["published_claims"] and strict["blocked_claims"] == 5
    assert strict["technical_errors"] == 5 and strict["model_calls"] > 0


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_sdk_serialization_and_minimal_tool_reply(sdk, monkeypatch, tmp_path):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "synthetic-credential")
    ca = tmp_path / "test-ca.pem"
    ca.touch()
    adapter = GigaChatLLM(ca_bundle_file=str(ca))
    client = sdk.return_value.__enter__.return_value
    reply = ToolCall("submit_verdicts", {"verdicts": [{"id": 1, "verdict": "SUPPORTED"}]})
    client.chat.return_value = SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content="", function_call=reply))])
    model = FactChecker(checker("historian", TEXT, []).repository, adapter)
    item = claim("historian", TEXT, "private-claim-key")
    assert CheckedClaim(item, model.check(ERA, item)).publication_status == "verified"
    request = client.chat.call_args.args[0]
    payload = json.loads(request.messages[-1].content)
    assert payload["claims"][0]["id"] == 1 and payload["claims"][0]["evidence"] == [TEXT]
    serialized = request.model_dump_json()
    for key in ("private-claim-key", "support_id", "evidence_id", "support_line", "source_id", "fragment_id"):
        assert key not in serialized
