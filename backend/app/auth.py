import logging
import os
import re
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import urlsplit

from authlib.integrations.base_client import OAuthError
from authlib.integrations.httpx_client import AsyncOAuth2Client
from authlib.integrations.starlette_client import OAuth
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response
from httpx2 import AsyncBaseTransport, HTTPError
from joserfc.errors import (
    BadSignatureError, ClaimError, DecodeError, ExpiredTokenError, InvalidKeyIdError,
    InvalidPayloadError, JoseError, KeyParameterError, MissingAlgorithmError,
    MissingClaimError, MissingKeyError, UnsupportedAlgorithmError,
)

from backend.app.auth_store import LOGIN_MAX_AGE, SESSION_MAX_AGE, AuthStore, Profile


CALLBACK = "/api/auth/google/callback"
GOOGLE_AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_DISCOVERY = "https://accounts.google.com/.well-known/openid-configuration"
GOOGLE_ID_TOKEN_CLOCK_SKEW_SECONDS = 30
SCOPES = "openid email profile"
LOOPBACK = ("127.0.0.1", "localhost")
PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
DIAGNOSTIC_HEADER = "X-Melodia-OAuth-Diagnostic"
logger = logging.getLogger(__name__)


class OAuthFailure(Exception):
    """Carries only a fixed application diagnostic."""


_CLAIM_LABELS = {
    "iss": "ISSUER", "aud": "AUDIENCE", "sub": "SUBJECT", "nonce": "NONCE",
    "iat": "IAT", "exp": "EXP", "nbf": "NBF", "azp": "AZP", "at_hash": "AT_HASH",
    "auth_time": "AUTH_TIME", "amr": "AMR",
}


def _id_token_diagnostic(error: JoseError) -> str:
    # Never include exception text, claim values or key identifiers in the response or log.
    if isinstance(error, ExpiredTokenError):
        return "OAUTH_ID_TOKEN_EXPIRED"
    if isinstance(error, ClaimError):
        # joserfc 1.8 uses InvalidClaimError for both wrong types and clock violations.
        if error.claim == "iat" and error.description == "The token was issued in the future":
            return "OAUTH_ID_TOKEN_IAT_FUTURE"
        if error.claim == "nbf" and error.description == "The token is not yet valid":
            return "OAUTH_ID_TOKEN_NOT_YET_VALID"
        label = _CLAIM_LABELS.get(error.claim, "CLAIM")
        reason = "MISSING" if isinstance(error, MissingClaimError) else "INVALID"
        return f"OAUTH_ID_TOKEN_{label}_{reason}"
    if isinstance(error, BadSignatureError):
        return "OAUTH_ID_TOKEN_SIGNATURE_INVALID"
    if isinstance(error, InvalidKeyIdError):
        return "OAUTH_ID_TOKEN_KEY_UNKNOWN"
    if isinstance(error, (MissingKeyError, KeyParameterError)):
        return "OAUTH_JWKS_INVALID"
    if isinstance(error, (MissingAlgorithmError, UnsupportedAlgorithmError)):
        return "OAUTH_ID_TOKEN_ALGORITHM_INVALID"
    if isinstance(error, (DecodeError, InvalidPayloadError)):
        return "OAUTH_ID_TOKEN_MALFORMED"
    return "OAUTH_ID_TOKEN_JOSE_ERROR"


@dataclass(frozen=True)
class AuthSettings:
    origin: str = "http://127.0.0.1:5173"
    environment: str = "development"
    db_path: str = "data/auth.db"
    client_id: str = ""
    client_secret: str = field(default="", repr=False)

    @classmethod
    def from_env(cls):
        load_dotenv(Path.cwd() / ".env")
        return cls(
            origin=os.getenv("MELODIA_PUBLIC_ORIGIN", cls.origin),
            environment=os.getenv("MELODIA_ENV", cls.environment),
            db_path=os.getenv("MELODIA_AUTH_DB", cls.db_path),
            client_id=os.getenv("GOOGLE_CLIENT_ID", "").strip(),
            client_secret=os.getenv("GOOGLE_CLIENT_SECRET", "").strip(),
        )

    def __post_init__(self):
        if self.environment not in {"development", "production"}:
            raise ValueError("Invalid MELODIA_ENV")
        if not re.fullmatch(r"https?://[a-z0-9.-]+(?::[0-9]+)?", self.origin):
            raise ValueError("MELODIA_PUBLIC_ORIGIN must be an origin with no path")
        if not self.secure and (self.environment == "production" or self.host not in LOOPBACK):
            raise ValueError("HTTPS is required outside loopback development")

    @property
    def host(self) -> str:
        return urlsplit(self.origin).hostname

    @property
    def secure(self) -> bool:
        return self.origin.startswith("https://")

    @property
    def redirect_uri(self) -> str:
        return self.origin + CALLBACK


def _google_picture(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        url = urlsplit(value)
        if (url.scheme == "https" and url.hostname and url.hostname.endswith(".googleusercontent.com")
                and url.username is None and url.password is None and url.port in (None, 443)):
            return value
    except ValueError:
        pass
    return None


class GoogleOIDC:
    def __init__(self, settings: AuthSettings, *, transport: AsyncBaseTransport | None = None):
        self.settings = settings
        self.client = OAuth().register(
            "google", client_id=settings.client_id, client_secret=settings.client_secret,
            server_metadata_url=GOOGLE_DISCOVERY,
            client_kwargs={"token_endpoint_auth_method": "client_secret_post", "timeout": 10,
                           "transport": transport},
        )

    async def authorization_url(self, state: str, nonce: str, verifier: str) -> str:
        # Use the HTTP client's public PKCE API so the verifier stays out of debug logs.
        async with AsyncOAuth2Client(
            self.settings.client_id, scope=SCOPES, redirect_uri=self.settings.redirect_uri,
            code_challenge_method="S256",
        ) as client:
            url, _ = client.create_authorization_url(
                GOOGLE_AUTHORIZE, state=state, nonce=nonce, code_verifier=verifier, access_type="online",
            )
        return url

    async def authenticate(self, code: str, nonce: str, verifier: str) -> tuple[str, Profile]:
        try:
            token = await self.client.fetch_access_token(
                redirect_uri=self.settings.redirect_uri, grant_type="authorization_code",
                code=code, code_verifier=verifier,
            )
        except OAuthError as error:
            diagnosis = "OAUTH_CODE_REJECTED" if error.error == "invalid_grant" else "OAUTH_TOKEN_EXCHANGE_FAILED"
            raise OAuthFailure(diagnosis) from None
        except (HTTPError, RuntimeError):
            raise OAuthFailure("OAUTH_PROVIDER_UNAVAILABLE") from None
        except (KeyError, TypeError, ValueError):
            raise OAuthFailure("OAUTH_TOKEN_RESPONSE_INVALID") from None
        if "id_token" not in token:
            raise OAuthFailure("OAUTH_ID_TOKEN_MISSING")
        if not isinstance(token["id_token"], str) or not token["id_token"]:
            raise OAuthFailure("OAUTH_ID_TOKEN_MALFORMED")
        try:
            claims = await self.client.parse_id_token(
                token, nonce=nonce, leeway=GOOGLE_ID_TOKEN_CLOCK_SKEW_SECONDS,
                claims_options={
                    "iss": {"values": ["https://accounts.google.com", "accounts.google.com"]},
                    "aud": {"value": self.settings.client_id},
                },
            )
        except JoseError as error:
            raise OAuthFailure(_id_token_diagnostic(error)) from None
        except (HTTPError, RuntimeError):
            raise OAuthFailure("OAUTH_JWKS_UNAVAILABLE") from None
        except KeyError as error:
            diagnosis = "OAUTH_JWKS_INVALID" if error.args == ("keys",) else "OAUTH_ID_TOKEN_FIELD_ERROR"
            raise OAuthFailure(diagnosis) from None
        except (TypeError, ValueError):
            raise OAuthFailure("OAUTH_ID_TOKEN_PARSE_ERROR") from None
        subject = claims.get("sub") if claims else None
        if not isinstance(subject, str) or not subject.strip() or len(subject) > 255:
            raise OAuthFailure("OAUTH_ID_TOKEN_SUBJECT_INVALID")
        name = claims.get("name")
        name = name.strip()[:256] if isinstance(name, str) else ""
        return subject, Profile(name or "Пользователь Google", _google_picture(claims.get("picture")))


def register_auth_routes(app: FastAPI, settings: AuthSettings, google: GoogleOIDC | None) -> None:
    prefix = "__Host-" if settings.secure else ""
    login_cookie_prefix = prefix + "melodia_login"
    session_cookie = prefix + "melodia_session"
    cookie_options = dict(path="/", httponly=True, samesite="lax", secure=settings.secure)

    def attempt_cookie(state: str) -> str:
        return login_cookie_prefix + "_" + sha256(state.encode()).hexdigest()

    def report(response: Response, diagnostic: str) -> Response:
        response.headers[DIAGNOSTIC_HEADER] = diagnostic
        if diagnostic != "OAUTH_ACCESS_DENIED":
            logger.warning("Google OAuth: %s", diagnostic)
        return response

    def redirect(status: str = "", diagnostic: str = "") -> Response:
        location = settings.origin + "/"
        if status:
            location += "?auth=" + status
        response = RedirectResponse(location, status_code=303, headers=PRIVATE_HEADERS)
        return report(response, diagnostic) if diagnostic else response

    def allowed_scheme(request: Request) -> bool:
        return not settings.secure or request.url.scheme == "https"

    def allowed_post(request: Request) -> bool:
        return allowed_scheme(request) and request.headers.getlist("origin") == [settings.origin]

    def forbidden() -> Response:
        return report(Response(status_code=403, headers=PRIVATE_HEADERS), "OAUTH_ORIGIN_REJECTED")

    @app.post("/api/auth/google/login", tags=["Auth"])
    async def login(request: Request):
        if not allowed_post(request):
            return forbidden()
        json_requested = request.headers.get("accept") == "application/json"
        if google is None:
            if json_requested:
                return report(Response(status_code=503, headers=PRIVATE_HEADERS), "OAUTH_NOT_CONFIGURED")
            return redirect("unavailable", "OAUTH_NOT_CONFIGURED")
        state, nonce, verifier = token_urlsafe(32), token_urlsafe(32), token_urlsafe(48)
        url = await google.authorization_url(state, nonce, verifier)
        browser = await run_in_threadpool(
            request.app.state.auth_store.begin_login, state, nonce, verifier,
        )
        response = (JSONResponse({"authorization_url": url}, headers=PRIVATE_HEADERS) if json_requested
                    else RedirectResponse(url, status_code=303, headers=PRIVATE_HEADERS))
        response.set_cookie(attempt_cookie(state), browser, max_age=LOGIN_MAX_AGE, **cookie_options)
        return response

    @app.get(CALLBACK, tags=["Auth"])
    async def callback(request: Request):
        if not allowed_scheme(request):
            return forbidden()
        if google is None:
            return redirect("unavailable", "OAUTH_NOT_CONFIGURED")
        query = request.query_params
        states, codes, errors = (query.getlist(key) for key in ("state", "code", "error"))
        if len(states) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", states[0]):
            return redirect("failed", "OAUTH_STATE_INVALID")
        login_cookie = attempt_cookie(states[0])
        browser = request.cookies.get(login_cookie)
        if not browser:
            return redirect("failed", "OAUTH_ATTEMPT_MISSING")
        store = request.app.state.auth_store
        attempt = await run_in_threadpool(store.claim_login, browser, states[0])
        if attempt is None:
            # A duplicate callback must leave the winning request's cookie and claim alone.
            return redirect("failed", "OAUTH_ATTEMPT_INACTIVE")

        session = None
        try:
            if errors == ["access_denied"] and not codes:
                response = redirect("denied", "OAUTH_ACCESS_DENIED")
            elif errors or len(codes) != 1 or not codes[0]:
                response = redirect("failed", "OAUTH_CALLBACK_INVALID")
            else:
                subject, profile = await google.authenticate(codes[0], *attempt)
                session = await run_in_threadpool(
                    store.finish_login, browser, request.cookies.get(session_cookie, ""), subject, profile,
                )
                if session is None:
                    response = redirect("failed", "OAUTH_ATTEMPT_INACTIVE")
                else:
                    response = redirect()
                    response.set_cookie(session_cookie, session, max_age=SESSION_MAX_AGE, **cookie_options)
        except OAuthFailure as error:
            response = redirect("failed", str(error))
        finally:
            if session is None:
                await run_in_threadpool(store.discard_login, browser)
        response.delete_cookie(login_cookie, **cookie_options)
        return response

    @app.get("/api/auth/me", tags=["Auth"])
    def current_user(request: Request):
        if not allowed_scheme(request):
            return forbidden()
        profile = (request.app.state.auth_store.get_profile(request.cookies.get(session_cookie, ""))
                   if google is not None else None)
        user = {"name": profile.name, "picture": profile.picture} if profile else None
        return JSONResponse({"user": user}, headers=PRIVATE_HEADERS)

    @app.get("/api/favorites", tags=["Favorites"])
    def list_favorites(request: Request):
        if not allowed_scheme(request):
            return forbidden()

        if google is None:
            return Response(status_code=401, headers=PRIVATE_HEADERS)

        store = request.app.state.auth_store
        session = request.cookies.get(session_cookie, "")
        ids = store.get_favorites(session)

        if ids is None:
            return Response(status_code=401, headers=PRIVATE_HEADERS)

        catalog = request.app.state.catalog
        recordings = []

        for recording_id in ids:
            item = catalog.get_favorite_recording(recording_id)
            if item is not None:
                recordings.append(item)

        return JSONResponse(
            {"favorites": recordings},
            headers=PRIVATE_HEADERS,
        )

    @app.put("/api/favorites/{recording_id}", tags=["Favorites"])
    def add_favorite(recording_id: str, request: Request):
        if not allowed_post(request):
            return forbidden()

        if google is None:
            return Response(status_code=401, headers=PRIVATE_HEADERS)

        store = request.app.state.auth_store
        session = request.cookies.get(session_cookie, "")

        if store.get_profile(session) is None:
            return Response(status_code=401, headers=PRIVATE_HEADERS)

        if request.app.state.catalog.get_favorite_recording(recording_id) is None:
            return Response(status_code=404, headers=PRIVATE_HEADERS)

        if not store.add_favorite(session, recording_id):
            return Response(status_code=401, headers=PRIVATE_HEADERS)

        return Response(status_code=204, headers=PRIVATE_HEADERS)

    @app.delete("/api/favorites/{recording_id}", tags=["Favorites"])
    def remove_favorite(recording_id: str, request: Request):
        if not allowed_post(request):
            return forbidden()

        if google is None:
            return Response(status_code=401, headers=PRIVATE_HEADERS)

        store = request.app.state.auth_store
        session = request.cookies.get(session_cookie, "")

        if not store.remove_favorite(session, recording_id):
            return Response(status_code=401, headers=PRIVATE_HEADERS)

        return Response(status_code=204, headers=PRIVATE_HEADERS)

    @app.post("/api/auth/logout", tags=["Auth"])
    def logout(request: Request):
        if not allowed_post(request):
            return forbidden()
        attempts = {name: value for name, value in request.cookies.items()
                    if name == login_cookie_prefix or name.startswith(login_cookie_prefix + "_")}
        if google is not None:
            request.app.state.auth_store.logout(request.cookies.get(session_cookie, ""),
                                                list(attempts.values()))
        response = Response(status_code=204, headers=PRIVATE_HEADERS)
        response.delete_cookie(session_cookie, **cookie_options)
        for name in attempts:
            response.delete_cookie(name, **cookie_options)
        return response
