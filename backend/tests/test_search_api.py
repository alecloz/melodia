import json

import pytest
import requests

from backend.app.agents.contracts import EraRequest
from backend.app.agents.observability import RunControl
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.search_api import ENDPOINTS, SearchSources


ERA = EraRequest(country_key="ENGLAND", year=1998)
ROWS = [
    {"url": "https://www.ons.gov.uk/jobs?utm_source=x#stats", "title": "British wages",
     "text": "In 1998 British households saw a rise in average wages."},
    {"url": "https://bankofengland.co.uk/prices", "title": "UK statistics",
     "text": "In 1998 the United Kingdom recorded lower annual inflation."},
]


@pytest.fixture
def search(tmp_path, monkeypatch):
    for name in ("EXA_API_KEY", "TAVILY_API_KEY"):
        monkeypatch.setenv(name, "offline-placeholder")
    monkeypatch.setenv("SEARCH_PRIMARY_PROVIDER", "exa")
    monkeypatch.setenv("SEARCH_FALLBACK_PROVIDER", "tavily")
    calls = []

    def run(responses):
        def post(url, **options):
            provider = next(key for key, address in ENDPOINTS.items() if address == url)
            calls.append(provider)
            body = options["json"]
            if provider == "exa":
                assert body["type"] == "lite" and body["contents"] == {"text": True}
            else:
                assert body["search_depth"] == "basic" and not body["include_answer"]
            status, results = responses.pop(0)
            response = requests.Response()
            response.status_code = status
            response._content = json.dumps({"results": results}).encode()
            response._content_consumed = True
            return response

        monkeypatch.setattr(requests, "post", post)
        provider = SearchSources(CatalogRepository(tmp_path / "catalog.db"))
        return provider.find(ERA, "economist", RunControl(lambda _: None))

    return run, calls


def test_primary_and_persistent_passages(search):
    run, calls = search
    first = run([(200, ROWS)])
    assert calls == ["exa"] and first.saved_evidence == 2
    assert {str(source.url) for source, _ in first.materials} == {
        "https://www.ons.gov.uk/jobs", "https://bankofengland.co.uk/prices",
    }
    cached = run([])
    assert cached.evidence_cache == "hit" and cached.materials == first.materials
    assert cached.external_calls == 0


def test_fallback(search):
    run, calls = search
    rows = [{"title": row["title"], "url": row["url"], "content": row["text"]} for row in ROWS]
    result = run([(429, []), (200, rows)])
    assert calls == ["exa", "tavily"] and result.fallback_reason == "HTTP_429"
    assert len(result.materials) == 2


def test_filter_before_evidence(search):
    run, calls = search
    rows = [*ROWS, dict(ROWS[0], url="https://mirror.org/one"),
            dict(ROWS[0], title="Canada", url="https://example.org/c", text="Canadian wages rose in 2005."),
            dict(ROWS[1], url="https://grokipedia.com/test", text="British wages in 1998 were very high in this survey.")]
    result = run([(200, rows)])
    assert calls == ["exa"]
    assert {source.url.host for source, _ in result.materials} == {"www.ons.gov.uk", "bankofengland.co.uk"}
    assert len(result.materials) == 2 and result.found_documents == 5
