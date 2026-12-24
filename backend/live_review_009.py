"""Capture current Direct LLM evaluation outputs and score manual reviews."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from backend.app.agents.alice_client import AliceClient
from backend.app.agents.gigachat_client import GigaChatLLM
from backend.app.agents.graph import ResearchOrchestrator
from backend.app.agents.llm import FakeLLM, LLMReply, ModelCallError
from backend.app.agents.narrative_factchecker import JUDGE_PROMPT, NarrativeFactChecker
from backend.app.agents.narrative_prompts import ROLE_PROMPTS, SYSTEM_PROMPT
from backend.app.agents.observability import RunControl
from backend.app.api_research import ResearchService
from backend.app.catalog.repository import CatalogRecording
from backend.evaluation.quality import GOLDEN, Reviews, calculate_metrics, load_dataset, review_template


def _fingerprint(text):
    return "sha256:" + sha256(text.encode("utf-8")).hexdigest()


def _scope(case):
    recording = None
    if case.recording:
        recording = CatalogRecording(
            recording_id=case.id,
            country_key=case.scope.country_key,
            release_year=case.scope.year,
            popularity_year=case.scope.year,
            evidence_ids=[],
            **case.recording.model_dump(),
        )
    return ResearchService._direct_scope(case.scope, recording)


def _outcome(reason):
    if reason == "MODEL_CONTENT_FILTER":
        return "moderation"
    if reason in {"JUDGE_UNCERTAIN", "MODEL_REFUSAL"}:
        return "refusal"
    if reason in {
        "INVALID_JUDGE_RESPONSE", "JUDGE_SERVICE_MARKERS", "JUDGE_EDITORIAL_COMMENT",
        "JUDGE_MISSING_MUSIC_SECTIONS", "EXCESSIVE_SHORTENING", "INVALID_MODEL_RESPONSE",
        "MODEL_INVALID_RESPONSE", "NO_FINDINGS", "EMPTY_NARRATIVE", "MODEL_OUTPUT_LIMIT",
        "UNEXPECTED_TOOL_CALL",
    }:
        return "invalid_response"
    return "technical_error"


def _configuration_error(error):
    return {
        "outcome": "technical_error",
        "reason": error.code if isinstance(error, ModelCallError) else "MODEL_CONFIGURATION_ERROR",
        "model_calls": 0,
    }


def _run_role(case, control, generator, judge):
    graph = ResearchOrchestrator(
        None, lambda _: generator, active_roles=(case.role,), parallelism=2,
        narrative_mode=True,
        narrative_factchecker=NarrativeFactChecker(judge) if judge is not None else None,
    )
    return graph.run(_scope(case), control=control).executions[case.role]


def _judge_result(execution):
    reviewed = execution.narrative_review_status == "model_reviewed"
    reason = execution.narrative_review_reason
    if execution.narrative_review_status == "not_run":
        return {"outcome": "not_run", "reason": "NO_GENERATED_NARRATIVE", "model_calls": 0}
    return {
        "outcome": "ok" if reviewed else _outcome(reason),
        "status": execution.narrative_review_status,
        "reason": reason,
        "text": execution.result.narrative,
        "model_calls": execution.narrative_review_calls,
    }


def _capture_case(case, track, generator_factory, judge_factory):
    row = {"id": case.id, "role": case.role, "scope": case.scope.model_dump(), "diagnostics": []}

    def control_for(phase):
        def observe(event):
            if event["event"] == "model_finished" and (phase != "golden_judge" or event["role"] == "factchecker"):
                fields = ("role", "call", "status", "reason", "provider_model", "prompt_tokens", "completion_tokens")
                row["diagnostics"].append({"phase": phase, **{key: event[key] for key in fields if key in event}})
        return RunControl(observe)

    judge = None
    judge_error = None
    if track in {"both", "judge"}:
        try:
            judge = judge_factory()
        except (ValueError, ModelCallError) as error:
            judge_error = _configuration_error(error)

    if track in {"both", "generation"}:
        control = control_for("generation_and_paired_review" if track == "both" else "generation")
        try:
            generator = generator_factory(control)
        except (ValueError, ModelCallError) as error:
            row["generation"] = _configuration_error(error)
            if track == "both":
                row["paired_judge"] = {"outcome": "not_run", "reason": "NO_GENERATED_NARRATIVE", "model_calls": 0}
        else:
            execution = _run_role(case, control, generator, judge)
            generated = next(iter(execution.generated_texts), None)
            reason = execution.result.reason_code
            row["generation"] = {
                "outcome": "ok" if generated else _outcome(reason), "reason": reason,
                "text": generated, "model_calls": execution.model_calls,
            }
            if track == "both":
                row["paired_judge"] = judge_error or _judge_result(execution)
    if track in {"both", "judge"}:
        row["judge_input"] = case.draft()
        if judge_error:
            row["judge"] = judge_error
        else:
            fixture = FakeLLM([LLMReply(content=row["judge_input"])])
            execution = _run_role(case, control_for("golden_judge"), fixture, judge)
            row["judge"] = _judge_result(execution)
    return row


def capture(dataset, ids, track, *, generator_factory, judge_factory, models):
    selected = [case for case in dataset.cases if not ids or case.id in ids]
    if ids and set(ids) != {case.id for case in selected}:
        raise ValueError("Unknown scenario ID")
    report = {
        "capture_id": str(uuid4()), "dataset": dataset.identity(),
        "track": track, "sample_size": len(selected), "models": models,
        "prompt_versions": {
            "generation_system": _fingerprint(SYSTEM_PROMPT),
            "generation_roles": {role: _fingerprint(prompt) for role, prompt in ROLE_PROMPTS.items()},
            "judge_system": _fingerprint(JUDGE_PROMPT),
        },
        "results": [_capture_case(case, track, generator_factory, judge_factory) for case in selected],
    }
    template = review_template(report, dataset)
    return report | calculate_metrics(report, dataset, Reviews.model_validate(template))


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False, indent=2)
        file.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=GOLDEN)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("validate", help="Validate the dataset locally")
    live = commands.add_parser("capture", help="Capture live outputs without touching the application database")
    live.add_argument("--live", action="store_true", required=True, help="Explicitly allow billable calls")
    live.add_argument("--cases", nargs="+", help="Golden case IDs (default: all)")
    live.add_argument("--track", choices=("both", "generation", "judge"), default="both")
    live.add_argument("--output", type=Path, required=True)
    template = commands.add_parser("template", help="Create a manual-review template offline")
    scoring = commands.add_parser("score", help="Aggregate manual reviews offline")
    for command in (template, scoring):
        command.add_argument("--capture", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
    scoring.add_argument("--reviews", type=Path, required=True)
    args = parser.parse_args(argv)
    dataset = load_dataset(args.dataset)
    if args.command == "validate":
        print(f"Golden Dataset {dataset.version}: {len(dataset.cases)} cases")
        return 0
    if args.output.exists():
        parser.error("Output already exists; choose a different path")
    if args.command == "capture":
        from dotenv import load_dotenv

        load_dotenv()
        model = "GigaChat-3-Ultra"
        report = capture(
            dataset, args.cases, args.track,
            generator_factory=lambda control: GigaChatLLM(model=model, run_control=control),
            judge_factory=AliceClient,
            models={"generation": model, "judge": AliceClient.MODEL},
        )
        _write_json(args.output, report)
    else:
        report = json.loads(args.capture.read_text(encoding="utf-8"))
        if report["dataset"] != dataset.identity():
            parser.error("Dataset does not match the capture")
        if args.command == "template":
            _write_json(args.output, review_template(report, dataset))
        else:
            reviews = Reviews.model_validate_json(args.reviews.read_bytes())
            _write_json(args.output, report | calculate_metrics(report, dataset, reviews))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
