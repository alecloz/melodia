import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from urllib.parse import parse_qs, urlsplit

import httpx2 as httpx
import pytest
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from authlib.oidc.core.util import create_half_hash
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import RSAKey

from backend.app.auth import CALLBACK, DIAGNOSTIC_HEADER, GOOGLE_AUTHORIZE, GOOGLE_DISCOVERY, AuthSettings, GoogleOIDC
from backend.app.catalog.repository import CatalogRepository
from backend.app.main import create_app


LOGIN = "/api/auth/google/login"
ME = "/api/auth/me"
LOGOUT = "/api/auth/logout"
PICTURE = "https://lh3.googleusercontent.com/fixture"


class MockGoogle:
    def __init__(self, settings, key, wrong_key):
        self.settings = settings
        self.key = key
        self.wrong_key = wrong_key
        self.exchanges = []
        self.pending = {}
        self.exchange_gate = None
        self.discovery_requests = 0
        self.jwks_requests = 0
        self.jwks_status = 200
        self.kid = "fixture"

    def send(self, request):
        if str(request.url) == GOOGLE_DISCOVERY:
            self.discovery_requests += 1
            return httpx.Response(200, json={
                "issuer": "https://accounts.google.com",
                "token_endpoint": "https://oauth2.googleapis.com/token",
                "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
                "id_token_signing_alg_values_supported": ["RS256"],
            })
        if str(request.url) == "https://www.googleapis.com/oauth2/v3/certs":
            self.jwks_requests += 1
            return httpx.Response(self.jwks_status, json={"keys": [self.key.as_dict(private=False)]})
        assert str(request.url) == "https://oauth2.googleapis.com/token"
        body = parse_qs(request.content.decode())
        self.exchanges.append(body)
        params, changes = self.pending[body["code"][0]]
        assert create_s256_code_challenge(body["code_verifier"][0]) == params["code_challenge"][0]
        assert body["client_id"] == [self.settings.client_id]
        assert body["client_secret"] == [self.settings.client_secret]
        assert body["redirect_uri"] == [self.settings.redirect_uri]
        assert body["grant_type"] == ["authorization_code"]
        if self.exchange_gate is not None:
            entered, release = self.exchange_gate
            entered.set()
            assert release.wait(5)
        if changes.get("reject_exchange"):
            return httpx.Response(400, json={"error": "invalid_grant", "error_description": "fixture-private-details"})
        now = int(time.time())
        claims = {
            "iss": "https://accounts.google.com", "aud": self.settings.client_id, "sub": "account-1",
            "iat": now, "exp": now + 300, "nonce": params["nonce"][0], "picture": PICTURE,
            "at_hash": create_half_hash("fixture-access-token", "RS256").decode(),
            "name": "Test Profile", "email": "profile@example.test",
        } | changes
        if missing := claims.pop("omit", None):
            del claims[missing]
        key = self.wrong_key if claims.pop("bad_signature", False) else self.key
        header = {"alg": claims.pop("algorithm", "RS256"), "kid": claims.pop("key_id", self.kid)}
        tokens = {"access_token": "fixture-access-token", "token_type": "Bearer"}
        if not claims.pop("no_id_token", False):
            tokens["id_token"] = claims.pop("malformed", None) or jwt.encode(
                header, claims, key, algorithms=["RS256", "RS512"],
            )
        return httpx.Response(200, json=tokens)

    def begin(self, client, **claims):
        response = client.post(LOGIN, headers={"Origin": self.settings.origin}, follow_redirects=False)
        assert response.status_code == 303
        location = urlsplit(response.headers["location"])
        assert location._replace(query="").geturl() == GOOGLE_AUTHORIZE
        params = parse_qs(location.query)
        code = f"auth-code-{len(self.pending)}"
        self.pending[code] = params, claims
        return response, params, {"state": params["state"][0], "code": code}

    def finish(self, client, **claims):
        _, _, callback = self.begin(client, **claims)
        return client.get(CALLBACK, params=callback, follow_redirects=False)


@pytest.fixture(scope="module")
def keys():
    return tuple(RSAKey.generate_key(2048, private=True, parameters={"kid": "fixture"}) for _ in range(2))


@pytest.fixture
def setup(tmp_path, keys):
    settings = AuthSettings(db_path=str(tmp_path / "auth.sqlite"), client_id="fixture-client",
                            client_secret="fixture-secret")
    google = MockGoogle(settings, *keys)
    app = create_app(
        repository=CatalogRepository(str(tmp_path / "catalog.sqlite")), auth_settings=settings,
        google_oidc=GoogleOIDC(settings, transport=httpx.MockTransport(google.send)),
    )
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        yield client, google


def attempt_cookie_name(response):
    return next(name for name in response.cookies if "melodia_login_" in name)


def test_login_validates_oidc_and_returns_only_current_profile(setup):
    client, google = setup
    response, params, callback = google.begin(client)
    assert params["scope"] == ["openid email profile"]
    assert params["response_type"] == ["code"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["redirect_uri"] == [google.settings.redirect_uri]
    assert params["access_type"] == ["online"]
    assert "Max-Age=600" in response.headers["set-cookie"]
    assert "fixture-secret" not in response.headers["location"]
    assert "fixture-secret" not in response.headers["set-cookie"]
    assert "HttpOnly" in response.headers["set-cookie"]
    assert params["nonce"][0] not in response.headers["set-cookie"]
    assert params["state"][0] not in response.headers["set-cookie"]

    result = client.get(CALLBACK, params=callback | {"next": "https://example.test"})
    assert result.headers["location"] == google.settings.origin + "/"
    assert result.headers["referrer-policy"] == "no-referrer"
    assert result.headers["cache-control"] == "no-store"
    session_header = next(header for header in result.headers.get_list("set-cookie")
                          if header.startswith("melodia_session="))
    for attribute in ("HttpOnly", "SameSite=lax", "Max-Age=86400", "Path=/"):
        assert attribute in session_header
    assert "Secure" not in session_header
    assert "Domain=" not in session_header
    assert attempt_cookie_name(response) not in client.cookies
    assert client.get(ME).json() == {"user": {"name": "Test Profile", "picture": PICTURE}}
    assert client.get(ME).headers["cache-control"] == "no-store"


def test_repeat_login_updates_same_user_and_rotates_session(setup):
    client, google = setup
    google.finish(client)
    previous = client.cookies["melodia_session"]
    google.finish(client, name="Updated Profile")
    assert client.cookies["melodia_session"] != previous
    assert client.get(ME).json()["user"]["name"] == "Updated Profile"
    with sqlite3.connect(google.settings.db_path) as db:
        assert db.execute("SELECT google_subject FROM users").fetchall() == [("account-1",)]
        assert db.execute("SELECT count(*) FROM sessions").fetchone() == (1,)
    with TestClient(client.app, base_url=google.settings.origin, cookies={"melodia_session": previous}) as old:
        assert old.get(ME).json() == {"user": None}


def test_second_login_does_not_invalidate_an_inflight_browser_callback(setup):
    client, google = setup
    google.finish(client)
    assert client.post(LOGOUT, headers={"Origin": google.settings.origin}).status_code == 204
    _, _, first = google.begin(client, exp=1)
    _, _, second = google.begin(client)

    failed = client.get(CALLBACK, params=first)
    assert failed.headers["location"].endswith("?auth=failed")
    assert failed.headers[DIAGNOSTIC_HEADER] == "OAUTH_ID_TOKEN_EXPIRED"
    assert len(google.exchanges) == 2
    accepted = client.get(CALLBACK, params=second)
    assert accepted.headers["location"] == google.settings.origin + "/"
    assert client.get(ME).json()["user"]["name"] == "Test Profile"


def test_twenty_logout_and_relogin_cycles_leave_only_one_user(setup):
    client, google = setup
    for cycle in range(20):
        assert google.finish(client).headers["location"] == google.settings.origin + "/"
        assert client.get(ME).json()["user"]["name"] == "Test Profile"
        assert client.post(LOGOUT, headers={"Origin": google.settings.origin}).status_code == 204
        assert client.get(ME).json() == {"user": None}
        assert not client.cookies
        assert len(google.exchanges) == cycle + 1
    for field in ("state", "nonce", "code_challenge"):
        assert len({params[field][0] for params, _ in google.pending.values()}) == 20
    assert len({body["code_verifier"][0] for body in google.exchanges}) == 20
    assert google.discovery_requests == google.jwks_requests == 1
    with sqlite3.connect(google.settings.db_path) as db:
        assert db.execute("SELECT count(*) FROM users").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM login_attempts").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM sessions").fetchone() == (0,)


def test_fresh_login_after_rejected_code_with_safe_diagnostics(setup, caplog):
    client, google = setup
    failed = google.finish(client, reject_exchange=True)
    assert failed.headers[DIAGNOSTIC_HEADER] == "OAUTH_CODE_REJECTED"
    assert "OAUTH_CODE_REJECTED" in caplog.text
    assert "fixture-private-details" not in caplog.text
    assert "fixture-private-details" not in failed.text
    assert not client.cookies
    assert client.get(ME).json() == {"user": None}
    assert google.finish(client).headers["location"] == google.settings.origin + "/"
    assert client.get(ME).json()["user"]["name"] == "Test Profile"
    assert len(google.exchanges) == 2


def test_logout_revokes_attempt_while_google_exchange_is_pending(setup):
    client, google = setup
    assert google.finish(client).status_code == 303
    start, _, callback = google.begin(client, name="Second Profile")
    cookie = attempt_cookie_name(start)
    entered, release = Event(), Event()
    google.exchange_gate = (entered, release)

    with ThreadPoolExecutor(1) as pool, TestClient(
        client.app, base_url=google.settings.origin, follow_redirects=False,
        cookies={cookie: client.cookies[cookie], "melodia_session": client.cookies["melodia_session"]},
    ) as pending:
        result = pool.submit(pending.get, CALLBACK, params=callback)
        try:
            assert entered.wait(5)
            assert client.post(LOGOUT, headers={"Origin": google.settings.origin}).status_code == 204
        finally:
            release.set()
        assert result.result().headers[DIAGNOSTIC_HEADER] == "OAUTH_ATTEMPT_INACTIVE"
        assert pending.get(ME).json() == {"user": None}
    assert not client.cookies
    assert len(google.exchanges) == 2


def test_fetch_login_requires_same_origin_even_with_json_requested(setup):
    client, google = setup
    headers = {"Accept": "application/json", "Origin": google.settings.origin}
    assert client.post(LOGIN, headers=headers | {"Origin": "null"}).status_code == 403
    assert not client.cookies
    result = client.post(LOGIN, headers=headers)
    assert result.status_code == 200
    assert urlsplit(result.json()["authorization_url"])._replace(query="").geturl() == GOOGLE_AUTHORIZE
    assert attempt_cookie_name(result) in client.cookies
    assert result.headers["cache-control"] == "no-store"
    assert google.exchanges == []


def test_expired_session_is_guest(setup):
    client, google = setup
    google.finish(client)
    with sqlite3.connect(google.settings.db_path) as db:
        db.execute("UPDATE sessions SET expires_at = unixepoch()")
    assert client.get(ME).json() == {"user": None}
    assert client.get("/api/catalog/eras").status_code == 200


def test_callback_requires_unexpired_state_from_same_browser(setup):
    client, google = setup
    _, _, callback = google.begin(client)
    assert client.get(CALLBACK, params=callback | {"state": "x" * 43}).headers["location"].endswith("?auth=failed")
    with TestClient(client.app, base_url=google.settings.origin, follow_redirects=False) as other:
        assert other.get(CALLBACK, params=callback).headers["location"].endswith("?auth=failed")
    assert google.exchanges == []
    with sqlite3.connect(google.settings.db_path) as db:
        db.execute("UPDATE login_attempts SET expires_at = unixepoch()")
    assert client.get(CALLBACK, params=callback).headers["location"].endswith("?auth=failed")
    assert google.exchanges == []
    assert client.get(ME).json() == {"user": None}


def test_concurrent_callback_can_only_be_used_once(setup):
    client, google = setup
    start, _, callback = google.begin(client)
    cookie = attempt_cookie_name(start)
    browser = client.cookies[cookie]

    def complete():
        with TestClient(client.app, base_url=google.settings.origin, follow_redirects=False,
                        cookies={cookie: browser}) as contender:
            return contender.get(CALLBACK, params=callback).headers["location"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        redirects = list(pool.map(lambda _: complete(), range(2)))
    assert sorted(redirects) == [google.settings.origin + "/", google.settings.origin + "/?auth=failed"]
    assert len(google.exchanges) == 1
    assert client.get(CALLBACK, params=callback).headers["location"].endswith("?auth=failed")
    assert len(google.exchanges) == 1


@pytest.mark.parametrize(("changes", "diagnostic"), [
    ({"nonce": "incorrect-nonce"}, "OAUTH_ID_TOKEN_NONCE_INVALID"),
    ({"nonce": None}, "OAUTH_ID_TOKEN_NONCE_INVALID"),
    ({"omit": "nonce"}, "OAUTH_ID_TOKEN_NONCE_MISSING"),
    ({"bad_signature": True}, "OAUTH_ID_TOKEN_SIGNATURE_INVALID"),
    ({"iss": "https://wrong.example.test"}, "OAUTH_ID_TOKEN_ISSUER_INVALID"),
    ({"aud": "wrong-client"}, "OAUTH_ID_TOKEN_AUDIENCE_INVALID"),
    ({"aud": ["wrong-client"], "azp": "fixture-client"}, "OAUTH_ID_TOKEN_AUDIENCE_INVALID"),
    ({"azp": "wrong-client"}, "OAUTH_ID_TOKEN_AZP_INVALID"),
    ({"at_hash": "wrong-hash"}, "OAUTH_ID_TOKEN_AT_HASH_INVALID"),
    ({"exp": 1}, "OAUTH_ID_TOKEN_EXPIRED"),
    ({"exp": "invalid"}, "OAUTH_ID_TOKEN_EXP_INVALID"),
    ({"omit": "exp"}, "OAUTH_ID_TOKEN_EXP_MISSING"),
    ({"iat": "invalid"}, "OAUTH_ID_TOKEN_IAT_INVALID"),
    ({"omit": "iat"}, "OAUTH_ID_TOKEN_IAT_MISSING"),
    ({"nbf": 4102444800}, "OAUTH_ID_TOKEN_NOT_YET_VALID"),
    ({"sub": ""}, "OAUTH_ID_TOKEN_SUBJECT_INVALID"),
    ({"omit": "sub"}, "OAUTH_ID_TOKEN_SUBJECT_MISSING"),
    ({"algorithm": "RS512"}, "OAUTH_ID_TOKEN_ALGORITHM_INVALID"),
    ({"no_id_token": True}, "OAUTH_ID_TOKEN_MISSING"),
    ({"malformed": "private-malformed-data"}, "OAUTH_ID_TOKEN_MALFORMED"),
    ({"key_id": "private-unknown-key"}, "OAUTH_ID_TOKEN_KEY_UNKNOWN"),
])
def test_rejects_invalid_id_token_without_exposing_provider_data(setup, changes, diagnostic, caplog):
    client, google = setup
    result = google.finish(client, **changes)
    assert result.headers["location"] == google.settings.origin + "/?auth=failed"
    assert result.headers[DIAGNOSTIC_HEADER] == diagnostic
    assert [record.getMessage() for record in caplog.records if record.name == "backend.app.auth"] == [
        "Google OAuth: " + diagnostic,
    ]
    assert len(google.exchanges) == 1
    assert client.get(ME).json() == {"user": None}
    for value in ("fixture-access-token", "fixture-secret", "profile@example.test", "Test Profile"):
        assert value not in result.text
        assert value not in caplog.text


@pytest.mark.parametrize("offset", [0, 0.68, 1, 5, 15, 29, 30, 31, 60])
def test_future_iat_respects_clock_skew_tolerance(setup, monkeypatch, offset):
    client, google = setup
    # Check several points within a second so the 680 ms case crosses a second boundary.
    # Verification takes place 150 ms after issuance on the backend's clock.
    second = int(time.time())
    for phase in (0.10, 0.25, 0.70):
        issued = int(second + phase + offset)
        checked = second + phase + 0.15
        with monkeypatch.context() as clock:
            clock.setattr(time, "time", lambda: checked)
            result = google.finish(client, iat=issued)
        if offset <= 30:
            assert result.headers["location"] == google.settings.origin + "/"
            assert client.post(LOGOUT, headers={"Origin": google.settings.origin}).status_code == 204
        else:
            assert result.headers["location"].endswith("?auth=failed")
            assert client.get(ME).json() == {"user": None}
            assert result.headers[DIAGNOSTIC_HEADER] == "OAUTH_ID_TOKEN_IAT_FUTURE"
    assert len(google.exchanges) == 3
    assert google.jwks_requests == 1


@pytest.mark.parametrize("expired_by", [29, 30, 31, 60])
def test_expiration_respects_library_clock_skew_boundary(setup, monkeypatch, expired_by):
    client, google = setup
    now = int(time.time())
    with monkeypatch.context() as clock:
        clock.setattr(time, "time", lambda: now)
        result = google.finish(client, iat=now - 300, exp=now - expired_by)
    if expired_by < 30:
        assert result.headers["location"] == google.settings.origin + "/"
    else:
        assert result.headers[DIAGNOSTIC_HEADER] == "OAUTH_ID_TOKEN_EXPIRED"
        assert client.get(ME).json() == {"user": None}


def test_cached_oauth_client_reads_current_time_on_each_login(setup, monkeypatch):
    client, google = setup
    now = int(time.time())
    with monkeypatch.context() as clock:
        clock.setattr(time, "time", lambda: now)
        assert google.finish(client, iat=now, exp=now + 60).headers["location"] == google.settings.origin + "/"
        assert client.post(LOGOUT, headers={"Origin": google.settings.origin}).status_code == 204
        now += 91
        assert google.finish(client, iat=now - 91, exp=now - 31).headers[DIAGNOSTIC_HEADER] == "OAUTH_ID_TOKEN_EXPIRED"
        assert google.finish(client).headers["location"] == google.settings.origin + "/"
    assert len(google.exchanges) == 3
    assert google.discovery_requests == google.jwks_requests == 1


def test_previous_nonce_cannot_be_reused_after_logout(setup):
    client, google = setup
    _, first, callback = google.begin(client)
    assert client.get(CALLBACK, params=callback).headers["location"] == google.settings.origin + "/"
    assert client.post(LOGOUT, headers={"Origin": google.settings.origin}).status_code == 204
    failed = google.finish(client, nonce=first["nonce"][0])
    assert failed.headers[DIAGNOSTIC_HEADER] == "OAUTH_ID_TOKEN_NONCE_INVALID"
    assert client.get(ME).json() == {"user": None}
    assert len(google.exchanges) == 2
    assert google.finish(client).headers["location"] == google.settings.origin + "/"
    assert google.discovery_requests == google.jwks_requests == 1


def test_key_rotation_refreshes_jwks_without_repeating_the_exchange(setup):
    client, google = setup
    assert google.finish(client).headers["location"] == google.settings.origin + "/"
    assert client.post(LOGOUT, headers={"Origin": google.settings.origin}).status_code == 204
    google.kid = "rotated"
    google.key = RSAKey.generate_key(2048, private=True, parameters={"kid": google.kid})
    assert google.finish(client, iss="accounts.google.com").headers["location"] == google.settings.origin + "/"
    assert google.discovery_requests == 1
    assert google.jwks_requests == len(google.exchanges) == 2


def test_jwks_outage_is_distinct_from_signature_failure(setup):
    client, google = setup
    google.jwks_status = 503
    result = google.finish(client)
    assert result.headers[DIAGNOSTIC_HEADER] == "OAUTH_JWKS_UNAVAILABLE"
    assert client.get(ME).json() == {"user": None}
    assert google.jwks_requests == len(google.exchanges) == 1


def test_denial_consumes_state_without_token_exchange(setup):
    client, google = setup
    start, _, callback = google.begin(client)
    cookie = attempt_cookie_name(start)
    browser = client.cookies[cookie]
    result = client.get(CALLBACK, params={"state": callback["state"], "error": "access_denied"})
    assert result.headers["location"].endswith("?auth=denied")
    assert client.get(ME).json() == {"user": None}
    client.cookies.set(cookie, browser)
    assert client.get(CALLBACK, params=callback).headers["location"].endswith("?auth=failed")
    assert google.exchanges == []


def test_logout_invalidates_only_own_session_and_requires_same_origin(setup):
    client, google = setup
    google.finish(client)
    previous = client.cookies["melodia_session"]
    with TestClient(client.app, base_url=google.settings.origin, follow_redirects=False) as other:
        google.finish(other, sub="account-2", name="Other Profile")
        for origin in ("https://foreign.example.test", "null", None):
            headers = {"Origin": origin} if origin is not None else {}
            for path in (LOGIN, LOGOUT):
                assert client.post(path, headers=headers).status_code == 403
        assert client.get(ME, params={"sub": "account-2"}).json()["user"]["name"] == "Test Profile"
        assert client.get("/api/auth/users/account-2").status_code == 404
        assert other.get(ME).json()["user"]["name"] == "Other Profile"
        assert client.get(LOGOUT).status_code == 405
        assert client.post(LOGOUT, headers={"Origin": google.settings.origin}, json={"sub": "account-2"}).status_code == 204
        assert client.get(ME).json() == {"user": None}
        assert "melodia_session" not in client.cookies
        client.cookies.set("melodia_session", previous)
        assert client.get(ME).json() == {"user": None}
        assert other.get(ME).json()["user"]["name"] == "Other Profile"


def test_guest_without_google_credentials(tmp_path):
    settings = AuthSettings(db_path=str(tmp_path / "auth.sqlite"))
    app = create_app(repository=CatalogRepository(str(tmp_path / "catalog.sqlite")), auth_settings=settings)
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        assert client.get(ME).json() == {"user": None}
        assert client.get("/api/catalog/eras").status_code == 200
        result = client.post(LOGIN, headers={"Origin": settings.origin})
        assert result.headers["location"].endswith("?auth=unavailable")
        assert not client.cookies


def test_production_requires_https_and_host_only_secure_cookies(tmp_path, keys):
    with pytest.raises(ValueError, match="HTTPS"):
        AuthSettings(environment="production")
    with pytest.raises(ValueError, match="HTTPS"):
        AuthSettings(origin="http://melodia.example.test")
    settings = AuthSettings(origin="https://melodia.example.test", environment="production",
                            db_path=str(tmp_path / "auth.sqlite"), client_id="client", client_secret="secret")
    google = MockGoogle(settings, *keys)
    app = create_app(
        repository=CatalogRepository(str(tmp_path / "catalog.sqlite")), auth_settings=settings,
        google_oidc=GoogleOIDC(settings, transport=httpx.MockTransport(google.send)),
    )
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        assert client.post("http://melodia.example.test" + LOGIN, headers={"Origin": settings.origin}).status_code == 403
        assert client.get("http://melodia.example.test" + ME).status_code == 403
        assert client.get("http://melodia.example.test/api/catalog/eras").status_code == 403
        assert client.get("https://foreign.example.test" + ME).status_code == 400
        start, _, callback = google.begin(client)
        finish = client.get(CALLBACK, params=callback)
        login_name = attempt_cookie_name(start)
        assert login_name.startswith("__Host-melodia_login_")
        for name, response in ((login_name, start), ("__Host-melodia_session", finish)):
            cookie = next(value for value in response.headers.get_list("set-cookie") if value.startswith(name + "="))
            for attribute in ("Secure", "HttpOnly", "SameSite=lax", "Path=/"):
                assert attribute in cookie
            assert "Domain=" not in cookie
