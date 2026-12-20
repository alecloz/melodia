"""Run the five TASK-009.4 control scenarios once and record aggregate results."""
import argparse
import json
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.main import app


SCENARIOS = [
    ("СССР 1988", {"country_key": "RU", "year": 1988}),
    ("СССР 1982", {"country_key": "RU", "year": 1982}),
    ("Англия 1975", {"country_key": "ENGLAND", "year": 1975}),
    ("США 1982", {"country_key": "US", "year": 1982}),
    ("Лунная соната", {"work_id": "moonlight"}),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenarios", type=int, nargs="+", choices=range(1, 6), default=range(1, 6))
    parser.add_argument("--output", type=Path, default=Path("reports/task-009-review-live.json"))
    args = parser.parse_args()
    output = args.output
    output.parent.mkdir(exist_ok=True)
    results = []
    with TestClient(app, base_url="http://localhost") as client:
        for index in dict.fromkeys(args.scenarios):
            label, selection = SCENARIOS[index - 1]
            path = "/api/research/classical/stream" if "work_id" in selection else "/api/research/stream"
            print(f"Starting {label}", flush=True)
            response = client.post(path, json=selection)
            body = json.loads(response.text.strip().splitlines()[-1].removeprefix("data: "))
            metrics = {"scenario": label, "http": response.status_code}
            for key in ("run_id", "mode", "status", "verification_status", "elapsed_ms", "source_count",
                        "verified_claims", "blocked_claims", "agents", "unavailable_sources", "error"):
                if key in body:
                    metrics[key] = body[key]
            metrics["published_claims"] = len(body.get("published_claims", []))
            metrics["published_words"] = sum(len(claim["text"].split()) for claim in body.get("published_claims", []))
            metrics["model_diagnostics"] = [
                {key: event[key] for key in ("role", "call_count", "diagnostic_code", "prompt_tokens",
                                             "completion_tokens", "finish_reason", "provider_stage")
                 if event.get(key) is not None}
                for event in body.get("agent_trace", []) if event["event"] == "model_finished"
            ]
            metrics["role_contexts"] = [
                {
                    "role": context["role"],
                    "size_bytes": context["size_bytes"],
                    "evidence_count": len(context["selected_evidence_ids"]),
                    "evidence_words": sum(len(item["fragment"].split()) for item in context["materials"]),
                    "excluded_for_context_limit": sum(item["reason"] == "context_limit" for item in context["excluded"]),
                }
                for context in body.get("context_inspector", []) if context["role"] != "factchecker"
            ]
            metrics["max_factcheck_context_bytes"] = max(
                (context["size_bytes"] for context in body.get("context_inspector", []) if context["role"] == "factchecker"),
                default=0,
            )
            metrics["recordings"] = len(client.get("/api/catalog", params=selection).json()["recordings"]) if "year" in selection else None
            results.append(metrics)
            if body.get("mode") == "live":
                output.with_suffix(f".scenario-{index}.sse").write_text(response.text, encoding="utf-8")
            output.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(metrics, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
