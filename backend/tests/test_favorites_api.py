import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.auth import AuthSettings, register_auth_routes
from backend.app.auth_store import AuthStore, Profile


ORIGIN = "http://localhost:5173"
HEADERS = {"Origin": ORIGIN}

TRACK = {
    "recording_id": "track-1",
    "title": "Test song",
    "artist": "Test artist",
    "country_key": "RU",
    "year": 1995,
}


class FakeCatalog:
    def get_favorite_recording(self, recording_id):
        return TRACK.copy() if recording_id == "track-1" else None


def create_session(store, subject):
    browser = store.begin_login("state", "nonce", "verifier")
    assert store.claim_login(browser, "state") is not None

    session = store.finish_login(
        browser, "", subject,
        Profile(name=subject, picture=None),
    )

    assert session is not None
    return session


@pytest.fixture
def api(tmp_path):
    app = FastAPI()
    store = AuthStore(str(tmp_path / "auth.db"))

    app.state.auth_store = store
    app.state.catalog = FakeCatalog()

    settings = AuthSettings(
        origin=ORIGIN,
        environment="development",
    )

    register_auth_routes(app, settings, object())

    with TestClient(app) as client:
        yield client, store


def authorize(client, store, subject="user-a"):
    session = create_session(store, subject)
    client.cookies.set("melodia_session", session)
    return session


def test_get_empty_favorites(api):
    client, store = api
    authorize(client, store)

    response = client.get("/api/favorites")

    assert response.status_code == 200
    assert response.json() == {"favorites": []}


def test_add_and_get_favorite(api):
    client, store = api
    authorize(client, store)

    response = client.put(
        "/api/favorites/track-1", headers=HEADERS
    )

    assert response.status_code == 204

    response = client.get("/api/favorites")

    assert response.status_code == 200
    assert response.json() == {"favorites": [TRACK]}


def test_duplicate_favorite(api):
    client, store = api
    authorize(client, store)

    for _ in range(2):
        response = client.put(
            "/api/favorites/track-1", headers=HEADERS
        )
        assert response.status_code == 204

    assert client.get("/api/favorites").json() == {
        "favorites": [TRACK]
    }


def test_delete_favorite(api):
    client, store = api
    authorize(client, store)

    client.put("/api/favorites/track-1", headers=HEADERS)

    for _ in range(2):
        response = client.delete(
            "/api/favorites/track-1", headers=HEADERS
        )
        assert response.status_code == 204

    assert client.get("/api/favorites").json() == {
        "favorites": []
    }


def test_unknown_recording(api):
    client, store = api
    authorize(client, store)

    response = client.put(
        "/api/favorites/unknown", headers=HEADERS
    )

    assert response.status_code == 404
    assert client.get("/api/favorites").json() == {
        "favorites": []
    }


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/favorites"),
    ("PUT", "/api/favorites/track-1"),
    ("DELETE", "/api/favorites/track-1"),
])
def test_unauthorized(api, method, path):
    client, _ = api

    response = client.request(
        method, path, headers=HEADERS
    )

    assert response.status_code == 401


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize("origin", [
    None,
    "https://untrusted.example",
])
def test_invalid_origin(api, method, origin):
    client, store = api
    authorize(client, store)

    headers = {"Origin": origin} if origin else {}

    response = client.request(
        method,
        "/api/favorites/track-1",
        headers=headers,
    )

    assert response.status_code == 403


def test_user_isolation(api):
    client, store = api

    first = authorize(client, store, "user-a")

    assert client.put(
        "/api/favorites/track-1", headers=HEADERS
    ).status_code == 204

    authorize(client, store, "user-b")

    assert client.get("/api/favorites").json() == {
        "favorites": []
    }

    assert client.delete(
        "/api/favorites/track-1", headers=HEADERS
    ).status_code == 204

    client.cookies.set("melodia_session", first)

    assert client.get("/api/favorites").json() == {
        "favorites": [TRACK]
    }


def test_favorites_private_cache(api):
    client, store = api
    authorize(client, store)

    response = client.get("/api/favorites")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"


def test_revoked_session(api):
    client, store = api
    session = authorize(client, store)

    store.logout(session, [])

    assert client.get("/api/favorites").status_code == 401

    assert client.put(
        "/api/favorites/track-1", headers=HEADERS
    ).status_code == 401

    assert client.delete(
        "/api/favorites/track-1", headers=HEADERS
    ).status_code == 401
