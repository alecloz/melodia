"""Независимые регрессионные проверки Melodia TASK-007.7.

Из корня проекта после сохранения в backend/tests/
python -m pytest -q backend/tests/test_melodia_007_7_review.py
Модель заменена локально. Граф, Harness, инструменты, проверка и SQLite настоящие.
"""

import json

import pytest
from pydantic import ValidationError

from backend import live_research
from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import EraRequest
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.graph import ResearchOrchestrator
from backend.app.agents.llm import LLMReply, ToolCall
from backend.app.agents.runtime import AgentHarness
from backend.app.agents.tools import ROLE_TOOLS, ToolRegistry
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.seed import seed_catalog


ERA = EraRequest(country_key="ENGLAND", year=1975)
MARKER = "RAW_DIAGNOSTIC_MARKER"
FACTS = {
    "musicologist": ("E1", "В 1975 году Queen выпустили Bohemian Rhapsody."),
    "historian": ("E3", "5 июня 1975 года 67,2% голосов в Великобритании были за сохранение членства в Европейском сообществе."),
    "cultural_expert": ("E4", "В 1975 году вышел фильм Кена Расселла «Томми» по рок-опере The Who."),
    "economist": ("E5", "В 1975 году годовой рост RPI по всем категориям в Великобритании составил 24,2%."),
    "political_scientist": ("E6", "5 июня 1975 года в Англии 68,7% голосов были за сохранение членства Великобритании в Европейском сообществе."),
}


class ScenarioModel:
    """Сценарий по роли, не зависящий от порядка запуска ветвей."""

    mode = "fake"

    def __init__(self, *, with_song=True, raw_reason=False):
        self.with_song = with_song
        self.raw_reason = raw_reason

    def complete(self, messages, tools, timeout, max_output_tokens):
        name = tools[0]["name"]
        if name == "submit_verdict":
            claim = json.loads(messages[1]["content"])["claim"]
            return LLMReply(tool_call=ToolCall(name, {
                "claim_id": claim["claim_id"],
                "status": "supported",
                "reason": "Сценарный вердикт для проверки передачи результата.",
                "evidence_ids": claim["evidence_ids"],
            }))

        role = next(key for key, tool in ROLE_TOOLS.items() if tool == name)
        if not any(msg["role"] == "function" for msg in messages):
            return LLMReply(tool_call=ToolCall(name, ERA.model_dump()))

        suffix, text = FACTS[role]
        data = {
            "role": role,
            "status": "ok",
            "claims": [{
                "role": role,
                "claim_id": f"{role}-C1",
                "text": text,
                "evidence_ids": [f"queen-1975-{suffix}"],
            }],
            "recording_ids": ["queen-1975"] if self.with_song and role == "musicologist" else [],
        }
        if self.raw_reason:
            data["reason_code"] = MARKER
        return LLMReply(content=json.dumps(data, ensure_ascii=False))


@pytest.fixture
def repo(tmp_path):
    catalog = CatalogRepository(str(tmp_path / "catalog.db"))
    seed_catalog(catalog)
    return catalog


@pytest.mark.parametrize("with_song", [True, False], ids=["control", "missing-track"])
def test_cli_requires_target_recording(monkeypatch, capsys, with_song):
    """Один и тот же сценарий с треком и без него должен дать разные коды."""
    model = ScenarioModel(with_song=with_song)
    monkeypatch.setattr(live_research, "GigaChatLLM", lambda: model)
    exit_code = live_research.main()
    report = json.loads(capsys.readouterr().out)
    assert set(report["roles"]) == set(FACTS)
    assert report["roles"]["musicologist"]["recording_ids"] == (
        ["queen-1975"] if with_song else []
    )
    if with_song:
        assert report["published"] == 5
        assert exit_code == 0
    else:
        assert exit_code == 1, "Успех без выбранной записи queen-1975"


def test_publication_is_independent_of_draft(repo):
    """После проверки черновик нельзя использовать для подмены текста."""
    model = ScenarioModel()
    result = ResearchOrchestrator(
        ContextBuilder(repo), lambda role: model, factchecker=FactChecker(repo, model)
    ).run(ERA)
    assert len(result.published_claims) == 5
    draft = result.executions["economist"].result.claims[0]
    original = FACTS["economist"][1]
    assert draft.text == original
    try:
        draft.text = "RPI = 999%"
    except (AttributeError, TypeError, ValidationError):
        # Защита на уровне неизменяемого контракта тоже допустима.
        assert draft.text == original
    published = [c.text for c in result.published_claims if c.role == "economist"]
    assert published == [original], (
        "В публикацию попал изменённый текст со старым вердиктом"
    )


def test_agent_trace_does_not_store_arbitrary_model_reason(repo):
    """В журнал допускаются только контролируемые приложением коды."""
    registry = ToolRegistry(ContextBuilder(repo), ERA, "economist")
    run = AgentHarness(llm=ScenarioModel(raw_reason=True)).run(registry)
    assert run.tool_calls == 1 and run.model_calls == 2
    assert run.result.status == "invalid"
    assert run.result.reason_code == "INVALID_MODEL_REASON"
    assert not run.result.claims and not run.result.recording_ids
    assert MARKER not in json.dumps(run.trace, ensure_ascii=False)


def test_checked_claim_and_verdict_are_defensive_copies(repo):
    """Изменения копий тезиса, вердикта и публикации не меняют снимок."""
    model = ScenarioModel()
    result = ResearchOrchestrator(
        ContextBuilder(repo), lambda role: model, factchecker=FactChecker(repo, model)
    ).run(ERA)
    item = next(c for c in result.checked_claims if c.claim.role == "economist")
    original_claim = item.claim.model_dump()
    original_verdict = item.verification.verdict.model_dump()
    draft = item.claim
    draft.text = "RPI = 999%"
    draft.evidence_ids.clear()
    verdict = item.verification.verdict
    verdict.evidence_ids.clear()
    verdict.status = "contradicted"
    published = next(c for c in result.published_claims if c.role == "economist")
    published.text = "RPI = 999%"
    published.evidence_ids.clear()

    assert item.claim.model_dump() == original_claim
    assert item.verification.verdict.model_dump() == original_verdict
    assert item.publishable
    assert next(c for c in result.published_claims if c.role == "economist").text == original_claim["text"]


def test_rejected_claim_cannot_be_promoted_by_mutating_verdict(repo):
    """Отклонённый факт остаётся отклонённым при изменении копии вердикта."""
    class RejectingModel(ScenarioModel):
        def complete(self, messages, tools, timeout, max_output_tokens):
            reply = super().complete(messages, tools, timeout, max_output_tokens)
            if tools[0]["name"] == "submit_verdict":
                claim = json.loads(messages[1]["content"])["claim"]
                if claim["role"] == "economist":
                    return LLMReply(tool_call=ToolCall("submit_verdict", {
                        **reply.tool_call.arguments,
                        "status": "contradicted",
                    }))
            return reply

    model = RejectingModel()
    result = ResearchOrchestrator(
        ContextBuilder(repo), lambda role: model, factchecker=FactChecker(repo, model)
    ).run(ERA)
    item = next(c for c in result.checked_claims if c.claim.role == "economist")
    assert not item.publishable
    verdict = item.verification.verdict
    verdict.status = "supported"
    assert item.verification.verdict.status == "contradicted"
    assert not item.publishable
    assert len(result.published_claims) == 4
    assert all(c.role != "economist" for c in result.published_claims)


def test_empty_result_uses_application_reason_only(repo):
    """Валидный пустой ответ сохраняет статус, причина берётся из Harness."""
    class EmptyModel(ScenarioModel):
        def complete(self, messages, tools, timeout, max_output_tokens):
            reply = super().complete(messages, tools, timeout, max_output_tokens)
            if reply.tool_call is not None:
                return reply
            return LLMReply(content=json.dumps({
                "role": "economist", "status": "empty", "reason_code": MARKER,
                "claims": [], "recording_ids": [],
            }))

    registry = ToolRegistry(ContextBuilder(repo), ERA, "economist")
    run = AgentHarness(llm=EmptyModel()).run(registry)
    assert run.result.status == "empty"
    assert run.result.reason_code == "NO_FINDINGS"
    assert run.trace[-1]["reason"] == "NO_FINDINGS"
    assert MARKER not in json.dumps(run.trace, ensure_ascii=False)
