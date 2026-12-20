import pytest

from backend.app.agents.contracts import Claim, EraRequest, Evidence
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.llm import FakeLLM, LLMReply, ToolCall
from backend.app.catalog.repository import CatalogRepository, CatalogSource


DETROIT = "It has been held every year since 1982, except 2020."
ELECTION = (
    "Despite the Democratic electoral gains, this election was the first time that "
    "the Republican Party had successfully defended a majority in either chamber of Congress since 1930."
)


@pytest.mark.parametrize(("draft", "fragment", "supported"), [
    pytest.param(
        "Гран-при в Детройте проходил с 1982 по 1988 год, за исключением 2020 года. "
        "Изначально гонки проводились в июне, но позже были перенесены на конец июня из-за жары.",
        DETROIT, False, id="historical_false_positive_detroit",
    ),
    pytest.param(
        "В 1982 году в США прошли выборы, которые стали первыми с 1930 года, "
        "когда Республиканская партия успешно защитила большинство в обеих палатах Конгресса.",
        ELECTION, False, id="historical_false_positive_congress",
    ),
    pytest.param(
        "Начиная с 1982 года гонка проводилась ежегодно. Исключением стал 2020 год.",
        DETROIT, True, id="open_period_paraphrase",
    ),
    pytest.param(
        "Республиканцы впервые после 1930 года удержали большинство в одной из палат Конгресса.",
        ELECTION, True, id="single_chamber_paraphrase",
    ),
    pytest.param(
        "По итогам голосования партия сохранила большинство в двух палатах парламента.",
        "The party retained its majority in both houses of parliament.",
        True, id="both_chambers_paraphrase",
    ),
    pytest.param(
        "Партия сохранила большинство в обеих палатах парламента.",
        "The party retained a majority in one of the two houses of parliament.",
        False, id="bounded_scope_expansion",
    ),
    pytest.param(
        "Гонки проходили в 1982–1988 годах. В 2020 году серию не проводили.",
        "Races took place from 1982 to 1988. No race was held in 2020.",
        True, id="date_in_separate_sentence",
    ),
    pytest.param(
        "Гонки проводились с 1982 по 1988 год, кроме 1985 года.",
        "Races took place from 1982 through 1988, with the exception of 1985.",
        True, id="exception_inside_interval",
    ),
    pytest.param(
        "Гонки проходили в 1982–1988 годах.",
        DETROIT, False, id="invented_endpoint",
    ),
    pytest.param(
        "В период с 1982 по 1988 год гонка проходила ежегодно.",
        DETROIT, True, id="explicit_subperiod_is_not_an_endpoint",
    ),
    pytest.param(
        "Республиканцы сохранили большинство в обеих палатах Конгресса.",
        "The Democrats held a majority in both chambers of Congress in the earlier election. "
        "The Republican Party defended its majority in either chamber.",
        False, id="different_subject_cannot_supply_both",
    ),
    pytest.param(
        "Республиканцы сохранили большинство в обеих палатах Конгресса.",
        "Republicans retained their majority in both chambers of Congress.",
        True, id="same_subject_and_supported_quantifier",
    ),
    pytest.param(
        "В ноябре уровень безработицы достиг 10,8 процента.",
        "The unemployment rate reached 10.8% in November.",
        True, id="decimal_and_unit_paraphrase",
    ),
    pytest.param(
        "В ноябре уровень безработицы достиг 18 процентов.",
        "The unemployment rate reached 10.8% in November.",
        False, id="changed_exact_rate",
    ),
    pytest.param(
        "В ноябре уровень безработицы составлял около 11 процентов.",
        "The unemployment rate reached 10.8% in November.",
        True, id="explicit_rounding",
    ),
])
def test_targeted_factchecker_evaluation(tmp_path, draft, fragment, supported):
    era = EraRequest(country_key="US", year=1982)
    repository = CatalogRepository(str(tmp_path / "eval.db"))
    repository.add_source(CatalogSource(source_id="source", title="Evaluation fixture", url="https://example.test/"))
    repository.add_evidence(Evidence(
        evidence_id="E1", source_id="source", **era.model_dump(), role="historian", fragment=fragment,
    ))
    claim = Claim(claim_id="claim", role="historian", text=draft, evidence_ids=["E1"])
    # Replay the failure mode: the model accepts the paraphrase and cites an existing, allowed ID.
    model = FakeLLM([LLMReply(tool_call=ToolCall("submit_verdict", {
        "claim_id": claim.claim_id, "status": "supported", "evidence_ids": ["E1"], "reason": "Supported",
    }))])
    result = FactChecker(repository, model).check(era, claim)
    assert (result.verdict.status == "supported") is supported
    assert result.status == "ok"


def test_only_verdict_citations_can_support_the_stronger_claim(tmp_path):
    era = EraRequest(country_key="US", year=1982)
    repository = CatalogRepository(str(tmp_path / "eval.db"))
    repository.add_source(CatalogSource(source_id="source", title="Evaluation fixture", url="https://example.test/"))
    for key, fragment in [
        ("E1", ELECTION),
        ("E2", "The Republican Party retained its majority in both chambers of Congress."),
    ]:
        repository.add_evidence(Evidence(
            evidence_id=key, source_id="source", **era.model_dump(), role="political_scientist", fragment=fragment,
        ))
    claim = Claim(
        claim_id="claim", role="political_scientist", evidence_ids=["E1", "E2"],
        text="Республиканская партия сохранила большинство в обеих палатах Конгресса.",
    )
    model = FakeLLM([LLMReply(tool_call=ToolCall("submit_verdict", {
        "claim_id": claim.claim_id, "status": "supported", "evidence_ids": ["E1"], "reason": "Supported",
    }))])
    result = FactChecker(repository, model).check(era, claim)
    assert result.verdict.status == "insufficient"
    assert result.reason_code == "UNSUPPORTED_QUANTIFIER"
