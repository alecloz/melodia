"""Versioned reference data and aggregation of human ratings."""

from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, HttpUrl, model_validator

from backend.app.agents.contracts import AgentContract, EraRequest, NonEmptyString, Role
from backend.app.agents.graph import ACTIVE_ROLES


GOLDEN = Path(__file__).with_name("golden_v1.json")


class Source(AgentContract):
    title: NonEmptyString
    url: HttpUrl


class Fact(AgentContract):
    id: NonEmptyString
    kind: Literal["correct", "factual_error", "anachronism", "fabricated"]
    input: NonEmptyString
    expected: NonEmptyString
    sources: list[NonEmptyString] = Field(min_length=1)


class Recording(AgentContract):
    artist: NonEmptyString
    title: NonEmptyString


class Case(AgentContract):
    id: NonEmptyString
    role: Role
    scope: EraRequest
    topic: NonEmptyString
    recording: Recording | None = None
    facts: list[Fact] = Field(min_length=2)

    @model_validator(mode="after")
    def check_scope(self):
        if (self.role == "musicologist") != (self.recording is not None):
            raise ValueError("Only a musicologist case must include a recording")
        if not any(fact.kind == "correct" for fact in self.facts):
            raise ValueError("Each case must test preservation of a correct fact")
        for fact in self.facts:
            if (fact.kind == "correct") != (fact.input == fact.expected):
                raise ValueError(f"{fact.id}: expected text must match only for correct facts")
        return self

    def draft(self) -> str:
        sentences = [fact.input for fact in self.facts]
        if self.role == "musicologist":
            return f"## Композиция\n{sentences[0]}\n\n## История создания\n{' '.join(sentences[1:])}"
        return " ".join(sentences)


class Dataset(AgentContract):
    version: NonEmptyString
    sources: dict[str, Source]
    cases: list[Case]

    @model_validator(mode="after")
    def validate_cases(self):
        if Counter(case.role for case in self.cases) != dict.fromkeys(ACTIVE_ROLES, 3):
            raise ValueError("Expected three cases per role")
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Duplicate case ID")
        facts = [fact for case in self.cases for fact in case.facts]
        if len({fact.id for fact in facts}) != len(facts):
            raise ValueError("Duplicate fact ID")
        if any(set(fact.sources) - self.sources.keys() for fact in facts):
            raise ValueError("Missing source reference")
        return self

    def identity(self) -> dict:
        return {"version": self.version, "sha256": sha256(self.model_dump_json().encode()).hexdigest()}


def load_dataset(path: Path = GOLDEN) -> Dataset:
    return Dataset.model_validate_json(path.read_bytes())


Count = Annotated[int, Field(ge=0, strict=True)]
FactOutcome = Literal[
    "preserved", "corrupted", "omitted", "corrected", "wrong_correction",
    "removed", "flagged", "missed", "pending",
]


class ClaimCounts(AgentContract):
    correct: Count
    incorrect: Count
    unverified: Count


class CaseReview(AgentContract):
    claims: ClaimCounts | None = None
    facts: dict[str, FactOutcome] = Field(default_factory=dict)
    introduced_errors: Count | None = None
    notes: str = ""


class Reviews(AgentContract):
    capture_id: NonEmptyString
    cases: dict[str, dict[Literal["generation", "judge", "paired_judge"], CaseReview]]


def review_template(report: dict, dataset: Dataset) -> dict:
    cases = {case.id: case for case in dataset.cases}
    rows = {}
    for row in report["results"]:
        case_id = row["id"]
        rows[case_id] = {}
        for stage in ("generation", "judge", "paired_judge"):
            result = row.get(stage)
            if result and result["outcome"] == "ok":
                annotation = {"claims": None, "notes": ""}
                if stage != "generation":
                    annotation["introduced_errors"] = None
                if stage == "judge":
                    annotation["facts"] = {fact.id: "pending" for fact in cases[case_id].facts}
                rows[case_id][stage] = annotation
    return {"capture_id": report["capture_id"], "cases": rows}


def _ratio(numerator: int, denominator: int) -> dict:
    return {
        "numerator": numerator, "denominator": denominator,
        "value": numerator / denominator if denominator else None,
    }


def calculate_metrics(report: dict, dataset: Dataset, reviews: Reviews) -> dict:
    if report["dataset"] != dataset.identity() or reviews.capture_id != report["capture_id"]:
        raise ValueError("Dataset or capture identity does not match the review")
    cases = {case.id: case for case in dataset.cases}
    rows = {row["id"]: row for row in report["results"]}
    if len(rows) != len(report["results"]) or set(rows) - cases.keys() or reviews.cases.keys() - rows.keys():
        raise ValueError("Unknown or duplicate case ID")

    before_errors = {"corrected", "wrong_correction", "removed", "flagged", "missed"}
    before_correct = {"preserved", "corrupted", "omitted"}
    rated = {stage: Counter() for stage in ("generation", "judge", "paired_judge")}
    outcomes = {stage: Counter() for stage in rated}
    breakdown = {}
    for case_id, row in rows.items():
        submitted = reviews.cases.get(case_id, {})
        breakdown[case_id] = {}
        for stage, counts in rated.items():
            result = row.get(stage)
            annotation = submitted.get(stage)
            if result:
                outcomes[stage][result["outcome"]] += 1
            if not result or result["outcome"] != "ok":
                if annotation is not None:
                    raise ValueError(f"{case_id}/{stage}: no successful answer to score")
                continue
            facts = {fact.id: fact for fact in cases[case_id].facts} if stage == "judge" else {}
            annotation = annotation or CaseReview()
            if annotation.facts.keys() - facts.keys():
                raise ValueError(f"{case_id}/{stage}: unknown fact ID")
            if stage == "generation" and annotation.introduced_errors is not None:
                raise ValueError(f"{case_id}: generation has no judge-introduced errors")
            counts["claim_reviews"] += annotation.claims is not None
            if annotation.claims is not None:
                counts.update(annotation.claims.model_dump())
            if annotation.introduced_errors is not None:
                counts["introduction_reviews"] += 1
                counts["cases_with_new_errors"] += annotation.introduced_errors > 0
            for fact_id, fact in facts.items():
                outcome = annotation.facts.get(fact_id, "pending")
                allowed = before_correct if fact.kind == "correct" else before_errors
                if outcome != "pending" and outcome not in allowed:
                    raise ValueError(f"{fact_id}: invalid outcome {outcome}")
                if outcome == "pending":
                    counts["pending_correct" if fact.kind == "correct" else "pending_errors"] += 1
                else:
                    counts[outcome] += 1
                    if outcome == "removed" and fact.kind == "fabricated":
                        counts["expected_removals"] += 1
            breakdown[case_id][stage] = annotation.model_dump()

    metrics = {}
    for stage, counts in rated.items():
        metrics[stage] = {
            "outcomes": dict(outcomes[stage]),
            "claim_reviews": counts["claim_reviews"],
            "unverified_claims": counts["unverified"],
            "factual_accuracy": _ratio(counts["correct"], counts["correct"] + counts["incorrect"]),
        }
        if stage != "generation":
            metrics[stage]["introduced_error_rate"] = _ratio(
                counts["cases_with_new_errors"], counts["introduction_reviews"],
            )
    counts = rated["judge"]
    detected = sum(counts[label] for label in before_errors - {"missed"})
    assessed_errors = detected + counts["missed"]
    metrics["judge"].update({
        "error_detection_rate": _ratio(detected, assessed_errors),
        "correction_accuracy": _ratio(counts["corrected"] + counts["expected_removals"], assessed_errors),
        "false_correction_rate": _ratio(counts["corrupted"], sum(counts[label] for label in before_correct)),
        "omitted_correct_facts": counts["omitted"],
        "pending_correct_facts": counts["pending_correct"],
        "pending_errors": counts["pending_errors"],
    })
    return {"metrics": metrics, "case_reviews": breakdown}
