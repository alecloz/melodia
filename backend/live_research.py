"""Run one legacy Live evaluation without changing the local catalog."""

import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import EraRequest
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.gigachat_client import GigaChatLLM
from backend.app.agents.graph import ACTIVE_ROLES, ResearchOrchestrator, ResearchResult
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.seed import seed_catalog


def summary(result: ResearchResult, elapsed: float) -> dict:
    generated = sum(len(run.result.claims) for run in result.executions.values())
    published = len(result.published_claims)
    return {
        "request": result.request.model_dump(),
        "elapsed_seconds": round(elapsed, 2),
        "research": result.status,
        "verification": result.verification_status,
        "roles": {
            role: {
                "status": run.result.status,
                "error": run.result.reason_code if run.result.status != "ok" else None,
                "model_calls": run.model_calls,
                "tool_calls": run.tool_calls,
                "elapsed_ms": run.trace[-1]["elapsed_ms"],
                "recording_ids": run.result.recording_ids,
                "claims": len(run.result.claims),
            }
            for role, run in result.executions.items()
        },
        "checks": [
            {
                "role": item.claim.role,
                "text": item.claim.text,
                "cited": item.claim.evidence_ids,
                "status": item.verification.status,
                "error": item.verification.reason_code,
                "verdict": item.verification.verdict.status,
                "verified_ids": item.verification.verdict.evidence_ids,
                "publishable": item.publishable,
            }
            for item in result.checked_claims
        ],
        "research_model_calls": result.research_model_calls,
        "verification_model_calls": result.verification_model_calls,
        "total_model_calls": result.model_calls,
        "search_calls": result.tool_calls,
        "generated": generated,
        "checked": len(result.checked_claims),
        "published": published,
        "blocked": generated - published,
    }


def main(*, request: EraRequest | None = None, target_recording_id: str = "kino-1982-sunny-days") -> int:
    with TemporaryDirectory() as directory:
        repo = CatalogRepository(str(Path(directory) / "catalog.db"))
        seed_catalog(repo)
        adapter = GigaChatLLM()
        graph = ResearchOrchestrator(
            ContextBuilder(repo), lambda role: adapter,
            factchecker=FactChecker(repo, adapter),
        )
        request = request or EraRequest(country_key="RU", year=1982)
        started = monotonic()
        result = graph.run(request)
        report = summary(result, monotonic() - started)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if (
            result.status == result.verification_status == "ok"
            and set(result.executions) == set(ACTIVE_ROLES)
            and target_recording_id in result.executions["musicologist"].result.recording_ids
            and all(run.result.claims for run in result.executions.values())
            and report["checked"] == report["generated"]
            and not report["blocked"]
        ) else 1


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        raise SystemExit(main())
    except Exception as error:
        # Never print provider exceptions, request headers or configuration values.
        print("Live setup or execution failed:", type(error).__name__)
        raise SystemExit(2) from None
