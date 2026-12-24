import sqlite3

import pytest

from backend.app.auth_store import AuthStore, Profile


def login(store, subject, previous=""):
    browser = store.begin_login("state", "nonce", "verifier")
    assert store.claim_login(browser, "state") is not None

    session = store.finish_login(
        browser,
        previous,
        subject,
        Profile(name=subject, picture=None),
    )

    assert session is not None
    return session


@pytest.fixture
def store(tmp_path):
    return AuthStore(str(tmp_path / "auth.db"))


def test_empty_favorites(store):
    session = login(store, "user-a")
    assert store.get_favorites(session) == []


def test_add_favorite(store):
    session = login(store, "user-a")

    assert store.add_favorite(session, "track-1")
    assert store.get_favorites(session) == ["track-1"]


def test_duplicate_favorite(store):
    session = login(store, "user-a")

    assert store.add_favorite(session, "track-1")
    assert store.add_favorite(session, "track-1")

    assert store.get_favorites(session) == ["track-1"]


def test_remove_favorite(store):
    session = login(store, "user-a")

    store.add_favorite(session, "track-1")
    store.add_favorite(session, "track-2")

    assert store.remove_favorite(session, "track-1")
    assert store.get_favorites(session) == ["track-2"]


def test_remove_missing_favorite(store):
    session = login(store, "user-a")

    assert store.remove_favorite(session, "missing")
    assert store.get_favorites(session) == []


def test_favorites_user_isolation(store):
    first = login(store, "user-a")
    second = login(store, "user-b")

    store.add_favorite(first, "track-1")
    store.add_favorite(second, "track-2")

    assert store.get_favorites(first) == ["track-1"]
    assert store.get_favorites(second) == ["track-2"]

    assert store.remove_favorite(second, "track-1")
    assert store.get_favorites(first) == ["track-1"]


def test_favorites_survive_logout(store):
    session = login(store, "user-a")
    store.add_favorite(session, "track-1")

    store.logout(session, [])

    assert store.get_favorites(session) is None

    new_session = login(store, "user-a")

    assert new_session != session
    assert store.get_favorites(new_session) == ["track-1"]


def test_favorites_survive_restart(store):
    session = login(store, "user-a")
    store.add_favorite(session, "track-1")

    reopened = AuthStore(store.path)

    assert reopened.get_favorites(session) == ["track-1"]


@pytest.mark.parametrize("session", ["", "invalid-session"])
def test_invalid_session(store, session):
    assert store.get_favorites(session) is None
    assert not store.add_favorite(session, "track-1")
    assert not store.remove_favorite(session, "track-1")


def test_expired_session(store):
    session = login(store, "user-a")
    store.add_favorite(session, "track-1")

    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE sessions SET expires_at = 0")

    assert store.get_favorites(session) is None
    assert not store.add_favorite(session, "track-2")
    assert not store.remove_favorite(session, "track-1")

    new_session = login(store, "user-a")

    assert store.get_favorites(new_session) == ["track-1"]


def test_favorites_order(store):
    session = login(store, "user-a")

    store.add_favorite(session, "track-1")
    store.add_favorite(session, "track-2")
    store.add_favorite(session, "track-3")

    assert store.get_favorites(session) == [
        "track-3",
        "track-2",
        "track-1",
    ]
