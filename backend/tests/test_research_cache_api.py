import sqlite3
from contextlib import closing
from hashlib import sha256
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app.agents.contracts import EraRequest
from backend.app.api_research import api_error
from backend.app.auth import AuthSettings
from backend.app.auth_store import Profile
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.seed import seed_catalog
from backend.app.main import create_app


PATH = "/api/research/cache"
ORIGIN = "http://localhost:5173"
HEADERS = {"Origin": ORIGIN}
BROWSER_A = "A" * 43
BROWSER_B = "B" * 43


def owner_key(browser, account=""):
    return sha256(f"{browser}:{account}".encode()).hexdigest()


def read_rows(path, sql):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql).fetchall()


def dump(path):
    with closing(sqlite3.connect(path)) as db:
        return tuple(db.iterdump())


def store_era(repo, owner, country, year, entries):
    repo.store_verified_research(
        owner,
        EraRequest(country_key=country, year=year),
        "context",
        "verification",
        [(rec, role, '{"complete":true}') for rec, role in entries],
        1,
    )


def create_session(store, subject):
    browser = store.begin_login("state", "nonce", "verifier")
    assert store.claim_login(browser, "state") is not None
    session = store.finish_login(browser, "", subject, Profile(name=subject, picture=None))
    assert session is not None
    return session


@pytest.fixture
def api(tmp_path):
    catalog_path = tmp_path / "catalog.db"
    auth_path = tmp_path / "auth.db"
    repo = CatalogRepository(str(catalog_path))
    seed_catalog(repo)
    app = create_app(
        repository=repo,
        music_service=object(),
        auth_settings=AuthSettings(origin=ORIGIN, db_path=str(auth_path)),
        google_oidc=object(),
    )
    a, b = owner_key(BROWSER_A), owner_key(BROWSER_B)
    store_era(repo, a, "RU", 1980, [
        ("", "historian"), ("song-1", "musicologist"), ("song-2", "musicologist"),
    ])
    store_era(repo, a, "RU", 2020, [("", "historian")])
    store_era(repo, a, "US", 1980, [("", "historian")])
    store_era(repo, a, "ENGLAND", 1980, [("", "historian")])
    store_era(repo, b, "RU", 1980, [("", "historian")])
    with closing(sqlite3.connect(catalog_path)) as db, db:
        db.execute(
            "INSERT INTO research_runs VALUES (?, ?, ?, ?, ?)",
            (a, "example-run", 1, "v1", '{"status":"ok"}'),
        )

    with TestClient(app, base_url="http://localhost") as client:
        client.cookies.set("melodia_research", BROWSER_A)
        store = app.state.auth_store
        account = create_session(store, "favorite-owner")
        assert store.add_favorite(account, "kino-1988")
        yield SimpleNamespace(
            client=client, app=app, repo=repo, store=store,
            a=a, b=b, account=account, catalog_path=catalog_path, auth_path=auth_path,
        )


def snapshot(api):
    return dump(api.catalog_path), dump(api.auth_path)


def rows(api):
    return set(read_rows(api.catalog_path, """
        SELECT owner, country_key, year, recording_id, role FROM verified_research
    """))


def assert_deleted(response, count):
    assert response.status_code == 200
    assert response.json() == {"deleted": count}
    assert response.headers["cache-control"] == "no-store"


def test_clear_all_only_removes_current_owners_cache_and_can_be_repeated(api):
    catalog, auth = snapshot(api)
    expected = {row for row in rows(api) if row[0] == api.b}
    assert_deleted(api.client.delete(PATH, headers=HEADERS), 6)
    assert rows(api) == expected

    # Every other table, including research history and the music catalogue, is intact.
    before_other_tables = [line for line in catalog if not line.startswith('INSERT INTO "verified_research"')]
    after_other_tables = [line for line in dump(api.catalog_path)
                          if not line.startswith('INSERT INTO "verified_research"')]
    assert after_other_tables == before_other_tables
    assert dump(api.auth_path) == auth
    assert api.store.get_favorites(api.account) == ["kino-1988"]

    before_repeat = snapshot(api)
    assert_deleted(api.client.delete(PATH, headers=HEADERS), 0)
    assert snapshot(api) == before_repeat


@pytest.mark.parametrize(("country", "year", "count"), [
    ("RU", 1980, 3), ("RU", 2020, 1), ("US", 1980, 1), ("ENGLAND", 1980, 1),
])
def test_clear_one_era_including_song_cache(api, country, year, count):
    before = rows(api)
    response = api.client.delete(PATH, params={"year": year, "country_key": country}, headers=HEADERS)
    assert_deleted(response, count)
    assert rows(api) == {row for row in before if row[:3] != (api.a, country, year)}


@pytest.mark.parametrize("query", [
    "typo=1",
    "country=RU&yr=1980",
    "country_key=RU&year=1980&typo=1",
    "country_key=RU",
    "year=1980",
    "country_key=&year=1980",
    "country_key=RU&year=",
    "country_key=RU&year",
    "=1980",
    "&&",
    "country_key=RU&year=1980&",
    "country_key=ru&year=1980",
    "country_key=UK&year=1980",
    "country_key=RU&year=abc",
    "country_key=RU&year=1980.0",
    "country_key=RU&year=%201980",
    "country_key=RU&year=%2B1980",
    "country_key=RU&year=1979",
    "country_key=RU&year=2021",
    "country_key=RU&country_key=RU&year=1980",
    "country_key=RU&year=1980&year=2020",
    "country_key=RU&country_key=US",
    "country_key=RU&year=1980&%79ear=1980",
])
def test_invalid_query_cannot_change_either_database(api, query):
    before = snapshot(api)
    response = api.client.delete(f"{PATH}?{query}", headers=HEADERS)
    assert response.status_code == 422
    assert response.json()["error"]["status"] == 422
    assert snapshot(api) == before


@pytest.mark.parametrize("headers", [
    {},
    {"Origin": "https://other.example"},
    {"Origin": "http://localhost:5174"},
    [("Origin", ORIGIN), ("Origin", "https://other.example")],
])
def test_disallowed_origin_cannot_change_either_database(api, headers):
    before = snapshot(api)
    assert api.client.delete(PATH, headers=headers).status_code == 403
    assert snapshot(api) == before


def test_second_loopback_origin_is_allowed(api):
    assert_deleted(api.client.delete(PATH, headers={"Origin": "http://127.0.0.1:5173"}), 6)


def test_production_requires_same_origin_and_secure_browser_cookie(api):
    origin = "https://melodia.example"
    app = create_app(
        repository=api.repo,
        music_service=object(),
        auth_settings=AuthSettings(origin=origin, environment="production"),
    )
    with TestClient(app, base_url=origin) as client:
        client.cookies.set("melodia_research", BROWSER_A)
        before = snapshot(api)
        assert_deleted(client.delete(PATH, headers={"Origin": origin}), 0)
        client.cookies.set("__Host-melodia_research", BROWSER_A)
        assert client.delete(PATH, headers=HEADERS).status_code == 403
        assert snapshot(api) == before
        assert_deleted(client.delete(PATH, headers={"Origin": origin}), 6)


@pytest.mark.parametrize("browser", [None, "malformed"])
def test_missing_or_invalid_browser_identity_never_creates_an_owner_or_deletes(api, browser):
    api.client.cookies.clear()
    if browser is not None:
        api.client.cookies.set("melodia_research", browser)
    api.client.cookies.set("melodia_session", api.account)
    before = snapshot(api)
    response = api.client.delete(PATH, headers=HEADERS)
    assert_deleted(response, 0)
    assert "set-cookie" not in response.headers
    assert snapshot(api) == before


def test_account_session_and_browser_partition_cache_and_logout_returns_to_guest(api):
    another_account = create_session(api.store, "other-account")
    user_a = owner_key(BROWSER_A, api.account)
    user_b = owner_key(BROWSER_A, another_account)
    other_browser = owner_key(BROWSER_B, api.account)
    for owner in (user_a, user_b, other_browser):
        store_era(api.repo, owner, "RU", 1980, [("", "historian")])

    api.client.cookies.set("melodia_session", api.account)
    api.client.headers["X-Melodia-Research-Client"] = "093bf708-92fd-491a-ad80-2208a8b89113"
    before = rows(api)
    assert_deleted(api.client.delete(PATH, headers=HEADERS), 1)
    remaining = {row for row in before if row[0] != user_a}
    assert rows(api) == remaining

    assert api.client.post("/api/auth/logout", headers=HEADERS).status_code == 204
    # Even replaying the invalidated account cookie resolves to this browser's guest cache.
    api.client.cookies.set("melodia_session", api.account)
    assert_deleted(api.client.delete(PATH, headers=HEADERS), 6)
    assert rows(api) == {row for row in remaining if row[0] != api.a}


def test_active_research_blocks_its_owner_until_worker_finishes(api, monkeypatch):
    research = api.app.state.research
    entered, release = Event(), Event()

    def blocked_research(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return api_error(503)

    async def start():
        return research.start(EraRequest(country_key="RU", year=1980), owner=api.a)

    monkeypatch.setattr(research, "_reuse", blocked_research)
    job = api.client.portal.call(start)

    async def finish():
        await job.result

    try:
        assert entered.wait(5)
        before = snapshot(api)
        for path in (PATH, f"{PATH}?country_key=RU&year=1980"):
            response = api.client.delete(path, headers=HEADERS)
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "RESEARCH_IN_PROGRESS"
            assert snapshot(api) == before
        api.client.cookies.set("melodia_research", BROWSER_B)
        assert_deleted(api.client.delete(PATH, headers=HEADERS), 1)
        assert all(row[0] == api.a for row in rows(api))
    finally:
        release.set()
        api.client.portal.call(finish)

    api.client.cookies.set("melodia_research", BROWSER_A)
    assert_deleted(api.client.delete(PATH, headers=HEADERS), 6)
