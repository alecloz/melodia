"""Replay an era run from its recorded URL set without contacting search providers."""

import argparse
import asyncio
from contextlib import closing
import json
from uuid import UUID

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import EraRequest
from backend.app.agents.observability import RunControl
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.research_sources import ResearchLibrary
from backend.app.catalog.search_api import SearchSources


def load_run(repository, run_id):
    with closing(repository._connect()) as db:
        rows = db.execute("SELECT payload FROM research_runs WHERE run_id=?", (str(run_id),)).fetchall()
    if len(rows) != 1:
        raise ValueError("Expected one saved run")
    run = json.loads(rows[0][0])
    era = EraRequest(country_key=run["country_key"], year=run["year"])
    recording = next((r for r in repository.find_recordings(era) if r.recording_id == run.get("recording_id")), None)
    if run.get("recording_id") and not recording:
        raise ValueError("Recording no longer available")
    urls = {agent["role"]: set(agent["discovered_urls"]) for agent in run["agents"]}
    return era, recording, SearchSources(repository, replay_urls=urls)


def extract_contexts(repository, era, recording, provider):
    library = ResearchLibrary(repository, era, recording)
    builder = ContextBuilder(library)
    for role, urls in provider.replay_urls.items():
        library.collect_role(provider, RunControl(lambda _: None), role)
        search = library.searches[role]
        snapshot = builder.build(era, role)
        yield dict(role=role, documents=search.found_documents, missing_urls=sorted(urls - set(search.discovered_urls)),
                   external_calls=search.external_calls, coverage=search.coverage, missing_topics=search.missing_topics,
                   stop_reason=search.stop_reason, excluded=snapshot.excluded, size_bytes=snapshot.size_bytes,
                   evidence=json.loads(snapshot.payload_json)["evidence"])


async def research(repository, era, recording, provider):
    from backend.app.api_research import ResearchJob, ResearchService

    service = ResearchService(repository, None, 1)
    service.source_provider = provider
    job = service.start(era, recording_id=recording.recording_id if recording else None)
    result = await job.result if isinstance(job, ResearchJob) else job
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=UUID, required=True)
    parser.add_argument("--with-gigachat", action="store_true", help="Run fresh live model calls on the local documents")
    args = parser.parse_args()
    catalog = CatalogRepository(readonly=True)
    inputs = load_run(catalog, args.run_id)
    if args.with_gigachat:
        asyncio.run(research(catalog, *inputs))
    else:
        print(json.dumps(list(extract_contexts(catalog, *inputs)), ensure_ascii=False, indent=2))
