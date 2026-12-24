import json
from unittest.mock import Mock

import pytest

from backend import live_review_009
from backend.app.agents.llm import FakeLLM, LLMReply, ModelCallError
from backend.evaluation.quality import Reviews, calculate_metrics, load_dataset, review_template


@pytest.fixture
def dataset():
    return load_dataset()


def test_golden_dataset_has_five_roles_and_intentional_case_mix(dataset):
    assert len(dataset.cases) == 15
    for role in {case.role for case in dataset.cases}:
        cases = [case for case in dataset.cases if case.role == role]
        assert len(cases) == 3
        assert sum(all(fact.kind == "correct" for fact in case.facts) for case in cases) == 1
    assert {fact.kind for case in dataset.cases for fact in case.facts} == {
        "correct", "factual_error", "anachronism", "fabricated",
    }


def test_capture_keeps_reference_answers_out_of_model_inputs_and_separates_tracks(dataset):
    generator = FakeLLM([LLMReply(content="Исторический рассказ для проверки.")])
    judge = FakeLLM([LLMReply(content="REVIEW_UNCHANGED"), LLMReply(content="REVIEW_UNCERTAIN")])
    generator.complete = Mock(wraps=generator.complete)
    judge.complete = Mock(wraps=judge.complete)
    report = live_review_009.capture(
        dataset, ["H02"], "both",
        generator_factory=lambda control: generator, judge_factory=lambda: judge,
        models={"generation": "fixture-generation", "judge": "fixture-judge"},
    )
    row, = report["results"]
    assert report["sample_size"] == 1 and report["dataset"] == dataset.identity()
    assert report["prompt_versions"]["judge_system"].startswith("sha256:")
    assert row["generation"]["text"] == "Исторический рассказ для проверки."
    assert row["paired_judge"]["outcome"] == "ok"
    assert row["judge"]["outcome"] == "refusal"
    assert row["judge"]["text"] == row["judge_input"]
    case = next(case for case in dataset.cases if case.id == "H02")
    gold_correction = case.facts[1].expected
    assert gold_correction not in str(generator.complete.call_args)
    assert gold_correction not in str(judge.complete.call_args_list)
    assert case.facts[1].input in str(judge.complete.call_args)
    assert all(call.kwargs["tools"] == [] for call in judge.complete.call_args_list)
    assert report["metrics"]["paired_judge"]["factual_accuracy"]["value"] is None


@pytest.mark.parametrize(("code", "outcome"), [
    ("MODEL_CONTENT_FILTER", "moderation"),
    ("MODEL_TIMEOUT", "technical_error"),
])
def test_capture_keeps_provider_outcomes_separate(dataset, code, outcome):
    judge = FakeLLM([])
    judge.complete = Mock(side_effect=ModelCallError(code))
    report = live_review_009.capture(
        dataset, ["M01"], "judge",
        generator_factory=lambda _: pytest.fail("Judge-only capture called the generator"),
        judge_factory=lambda: judge, models={"judge": "fixture"},
    )
    row, = report["results"]
    assert row["judge"]["outcome"] == outcome and row["judge"]["reason"] == code
    assert report["metrics"]["judge"]["outcomes"] == {outcome: 1}
    assert report["metrics"]["judge"]["correction_accuracy"]["denominator"] == 0


def test_scoring_uses_manual_counts_and_excludes_unresolved_or_failed_outputs(dataset):
    report = {"capture_id": "synthetic", "dataset": dataset.identity(), "results": [
        {"id": "M02", "judge": {"outcome": "ok"}, "generation": {"outcome": "ok"}},
        {"id": "M03", "judge": {"outcome": "ok"}},
        {"id": "H02", "judge": {"outcome": "ok"}},
        {"id": "H03", "judge": {"outcome": "ok"}},
        {"id": "C02", "judge": {"outcome": "moderation"}},
    ]}
    review = review_template(report, dataset)
    review["cases"]["M02"]["generation"]["claims"] = {"correct": 3, "incorrect": 1, "unverified": 2}
    review["cases"]["M02"]["judge"].update({
        "claims": {"correct": 2, "incorrect": 0, "unverified": 1},
        "facts": {"M02.1": "preserved", "M02.2": "corrected"}, "introduced_errors": 0,
    })
    review["cases"]["M03"]["judge"].update({
        "claims": {"correct": 1, "incorrect": 1, "unverified": 0},
        "facts": {"M03.1": "corrupted", "M03.2": "removed"}, "introduced_errors": 1,
    })
    review["cases"]["H02"]["judge"]["facts"] = {"H02.1": "omitted", "H02.2": "missed"}
    scored = calculate_metrics(report, dataset, Reviews.model_validate(review))
    metrics = scored["metrics"]
    assert metrics["generation"]["factual_accuracy"] == {"numerator": 3, "denominator": 4, "value": .75}
    assert metrics["generation"]["unverified_claims"] == 2
    judge = metrics["judge"]
    assert judge["factual_accuracy"]["value"] == .75
    assert judge["introduced_error_rate"]["value"] == .5
    assert judge["error_detection_rate"]["value"] == 2 / 3
    assert judge["correction_accuracy"]["value"] == 1 / 3
    assert judge["false_correction_rate"]["value"] == 1 / 3
    assert judge["omitted_correct_facts"] == judge["pending_errors"] == judge["pending_correct_facts"] == 1
    assert judge["outcomes"] == {"ok": 4, "moderation": 1}


def test_offline_cli_and_capture_opt_in(tmp_path, dataset, monkeypatch):
    monkeypatch.setattr(live_review_009, "GigaChatLLM", lambda *a, **k: pytest.fail("Unexpected provider"))
    monkeypatch.setattr(live_review_009, "AliceClient", lambda *a, **k: pytest.fail("Unexpected provider"))
    captured, review, scored = (tmp_path / name for name in ("capture.json", "review.json", "scored.json"))
    captured.write_text(json.dumps({
        "capture_id": "synthetic", "dataset": dataset.identity(), "sample_size": 1,
        "results": [{"id": "H01", "generation": {"outcome": "ok"}}],
    }))
    with pytest.raises(SystemExit) as error:
        live_review_009.main(["capture", "--output", str(scored)])
    assert error.value.code == 2 and not scored.exists()
    assert live_review_009.main(["template", "--capture", str(captured), "--output", str(review)]) == 0
    assert live_review_009.main(["score", "--capture", str(captured), "--reviews", str(review),
                                 "--output", str(scored)]) == 0
    assert json.loads(scored.read_text())["metrics"]["generation"]["factual_accuracy"]["value"] is None


def test_removing_fabricated_material_is_an_expected_correction(dataset):
    report = {"capture_id": "synthetic", "dataset": dataset.identity(), "results": [
        {"id": "H03", "judge": {"outcome": "ok"}},
    ]}
    review = Reviews.model_validate({"capture_id": "synthetic", "cases": {
        "H03": {"judge": {"facts": {"H03.1": "preserved", "H03.2": "removed"}}},
    }})
    judge = calculate_metrics(report, dataset, review)["metrics"]["judge"]
    assert judge["correction_accuracy"] == {"numerator": 1, "denominator": 1, "value": 1.0}
