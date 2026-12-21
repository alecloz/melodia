import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, HttpUrl, ValidationError
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.app.agents.contracts import ClassicalRequest, ClassicalScope, EraRequest, ResearchScope
from backend.app.agents.observability import RunControl
from backend.app.api_contracts import (
    CatalogQuery, CatalogResponse, EraResearchRequest, ErrorResponse, HealthResponse,
    PlaybackCandidate, PlaybackRequest, PlaybackResponse, ResearchResponse,
)
from backend.app.api_research import ModelFactory, ResearchService, api_error
from backend.app.auth import LOOPBACK, AuthSettings, GoogleOIDC, register_auth_routes
from backend.app.auth_store import AuthStore
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.classical import WORKS
from backend.app.catalog.curation import HELD, seed_builtin
from backend.app.music.factory import create_music_service
from backend.app.music.models import Provider, Track
from backend.app.music.service import MusicService


logger = logging.getLogger(__name__)
ResearchClient = Annotated[UUID | None, Header(alias="X-Melodia-Research-Client")]
ERROR_DESCRIPTIONS = {
    404: "Recording absent from the requested era",
    422: "Invalid request",
    429: "Concurrent research limit reached",
    500: "Internal error",
    503: "Model provider unavailable",
}


def error_responses(*statuses: int) -> dict:
    return {
        status: {"model": ErrorResponse, "description": ERROR_DESCRIPTIONS[status]}
        for status in statuses
    }


def error_json(response: ErrorResponse, headers: dict | None = None) -> JSONResponse:
    if response.error.status == 429:
        headers = {"Retry-After": "2", **(headers or {})}
    return JSONResponse(response.model_dump(mode="json"), response.error.status, headers=headers)


class SafeApiRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def route(request: Request):
            try:
                return await handler(request)
            except (RequestValidationError, HTTPException):
                raise
            except Exception:
                logger.error("API request failed with INTERNAL_ERROR")
                return error_json(api_error(500))

        return route


class RequireHTTPS:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["scheme"] != "https":
            await Response(status_code=403, headers={"Cache-Control": "no-store"})(scope, receive, send)
            return
        await self.app(scope, receive, send)


class ResearchStream(StreamingResponse):
    media_type = "text/event-stream"

    def __init__(self, content: AsyncIterator[str], control: RunControl):
        super().__init__(content, headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        self.control = control

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_stream() -> None:
            try:
                await self.stream_response(send)
            except OSError:
                self.control.cancelled.set()

        try:
            # Always watch receive, including on ASGI 2.4+ while the stream waits for the model.
            async with asyncio.TaskGroup() as tasks:
                disconnect = tasks.create_task(self.listen_for_disconnect(receive))
                stream = tasks.create_task(send_stream())
                await asyncio.wait((disconnect, stream), return_when=asyncio.FIRST_COMPLETED)
                self.control.cancelled.set()
                disconnect.cancel()
                stream.cancel()
        finally:
            self.control.cancelled.set()


def _public_url(value: str | None) -> HttpUrl | None:
    if value is None:
        return None
    try:
        url = HttpUrl(value)
    except ValidationError:
        return None
    if url.scheme == "https" and url.username is None and url.password is None:
        return url
    return None


def _playback_candidates(
    service: MusicService, track: Track, excluded: set[Provider],
) -> list[PlaybackCandidate]:
    candidates = []
    for source in service.search_playback(track, excluded):
        embed_url = _public_url(source.embed_url)
        source_url = _public_url(source.source_url)
        if embed_url is None or source_url is None:
            continue
        candidates.append(PlaybackCandidate(
            provider=source.provider,
            media_type="audio" if source.provider == Provider.BANDCAMP else "video",
            embed_url=embed_url, source_url=source_url,
            duration_seconds=source.duration_seconds, thumbnail_url=_public_url(source.thumbnail_url),
        ))
    return candidates


def create_app(
    *,
    repository: CatalogRepository | None = None,
    music_service: MusicService | None = None,
    model_factory: ModelFactory | None = None,
    max_researches: int = 2,
    auth_settings: AuthSettings | None = None,
    google_oidc: GoogleOIDC | None = None,
) -> FastAPI:
    if type(max_researches) is not int or max_researches < 1:
        raise ValueError("Expected a positive research limit")

    auth = auth_settings if auth_settings is not None else AuthSettings.from_env()
    google = google_oidc
    if google is None and auth.client_id and auth.client_secret:
        google = GoogleOIDC(auth)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        catalog = repository
        if catalog is None:
            catalog = CatalogRepository(held_ids=tuple(HELD))
            seed_builtin(catalog)
        app.state.catalog = catalog
        app.state.music = music_service if music_service is not None else create_music_service()
        app.state.research = ResearchService(catalog, model_factory, max_researches)
        if google is not None:
            app.state.auth_store = AuthStore(auth.db_path)
        yield

    app = FastAPI(title="Melodia API", version="0.8.0", lifespan=lifespan, redoc_url=None)
    app.router.route_class = SafeApiRoute
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "X-Melodia-Research-Client"],
        expose_headers=["Retry-After"],
    )
    if auth.environment == "production":
        app.add_middleware(RequireHTTPS)
    hosts = [auth.host] if auth.environment == "production" else [*LOOPBACK, auth.host]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts, www_redirect=False)
    register_auth_routes(app, auth, google)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError):
        return error_json(api_error(422))

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        return error_json(api_error(error.status_code), headers=error.headers)

    @app.get("/api/health", tags=["System"])
    def health() -> HealthResponse:
        """Check that the application responds without contacting the model provider."""
        return HealthResponse()

    @app.get("/api/catalog", tags=["Music"], responses=error_responses(422, 500))
    def catalog(era: Annotated[CatalogQuery, Query()], request: Request) -> CatalogResponse:
        """List only the recordings for this country and year. An empty era returns an empty list."""
        selected_era = EraRequest(**era.model_dump())
        recordings = request.app.state.catalog.find_recordings(selected_era)
        return CatalogResponse(**selected_era.model_dump(), recordings=recordings)

    @app.get("/api/catalog/eras", tags=["Music"], responses=error_responses(500))
    def catalog_eras(request: Request) -> list[EraRequest]:
        """List distinct eras with at least one recording in the catalog."""
        return request.app.state.catalog.list_recorded_eras()

    @app.post("/api/research", tags=["Research"], responses=error_responses(404, 422, 429, 500, 503))
    async def research(selection: EraResearchRequest, request: Request, research_client: ResearchClient = None) -> ResearchResponse:
        """Run five research agents, verify their findings and return the publishable result."""
        era = EraRequest(country_key=selection.country_key, year=selection.year)
        job = request.app.state.research.start(era, client_id=research_client, recording_id=selection.recording_id)
        if isinstance(job, ErrorResponse):
            return error_json(job)

        async def watch_disconnect() -> None:
            while (await request.receive())["type"] != "http.disconnect":
                pass

        disconnected = asyncio.create_task(watch_disconnect())
        try:
            await asyncio.wait((job.result, disconnected), return_when=asyncio.FIRST_COMPLETED)
            if not job.result.done():
                return Response(status_code=499)
            outcome = job.result.result()
        finally:
            job.control.cancelled.set()
            disconnected.cancel()
            await asyncio.gather(disconnected, return_exceptions=True)
        if isinstance(outcome, ErrorResponse):
            return error_json(outcome)
        if outcome is None:
            return error_json(api_error(500))
        return outcome

    @app.post(
        "/api/research/stream", tags=["Research"], status_code=200, response_class=ResearchStream,
        responses={
            200: {
                "description": (
                    "SSE progress from the same workflow. Events: research_started, agent_started, "
                    "model_started, model_finished, tool_started, tool_finished, agent_finished, "
                    "verification_started, verification_finished. The terminal research_finished "
                    "contains the research response. A terminal error contains the structured error."
                ),
                "content": {"text/event-stream": {"schema": {"type": "string"}}},
            },
            **error_responses(404, 422, 429, 500),
        },
    )
    async def stream(selection: EraResearchRequest, request: Request, research_client: ResearchClient = None):
        """Stream progress using a POST body. Read incrementally with fetch or curl --no-buffer."""
        era = EraRequest(country_key=selection.country_key, year=selection.year)
        return start_stream(era, request, research_client, recording_id=selection.recording_id)

    @app.post("/api/research/classical/stream", tags=["Research"], status_code=200, response_class=ResearchStream,
              responses=error_responses(422, 429, 500))
    async def classical_stream(selection: ClassicalRequest, request: Request, research_client: ResearchClient = None):
        work = WORKS[selection.work_id]
        scope = ClassicalScope(work_id=selection.work_id, **asdict(work))
        return start_stream(scope, request, research_client)

    def start_stream(era: ResearchScope, request: Request, research_client: UUID | None, *, recording_id: str | None = None):
        loop = asyncio.get_running_loop()
        messages: asyncio.Queue[tuple[str, BaseModel]] = asyncio.Queue()

        def send(name: str, data: BaseModel) -> None:
            loop.call_soon_threadsafe(messages.put_nowait, (name, data))

        job = request.app.state.research.start(era, send, client_id=research_client, recording_id=recording_id)
        if isinstance(job, ErrorResponse):
            return error_json(job)

        async def events() -> AsyncIterator[str]:
            while True:
                name, data = await messages.get()
                yield f"event: {name}\ndata: {data.model_dump_json()}\n\n"
                if name in {"research_finished", "error"}:
                    return

        return ResearchStream(events(), job.control)

    @app.post("/api/playback", tags=["Music"], responses=error_responses(404, 422, 500))
    def playback(body: PlaybackRequest, request: Request) -> PlaybackResponse:
        """Find ranked embed candidates. Exclude providers to request a fallback."""
        era = EraRequest(country_key=body.country_key, year=body.year)
        recording = next(
            (item for item in request.app.state.catalog.find_recordings(era)
             if item.recording_id == body.recording_id),
            None,
        )
        if recording is None:
            return error_json(api_error(404, recording=True))
        if recording.approved_playback is None:
            track = Track(title=recording.title, artist=recording.artist, release_year=recording.release_year)
            candidates = _playback_candidates(
                request.app.state.music, track, {Provider(provider) for provider in body.excluded_providers},
            )
        else:
            candidates = [
                PlaybackCandidate(
                    provider=source.provider,
                    embed_url=source.embed_url,
                    source_url=source.source_url,
                    media_type="audio" if source.provider == "bandcamp" else "video",
                    verification=source.verification,
                )
                for provider in ("bandcamp", "rutube", "youtube") if provider not in body.excluded_providers
                for source in recording.approved_playback if source.provider == provider
            ]
        return PlaybackResponse(
            recording_id=recording.recording_id, title=recording.title, artist=recording.artist,
            status="candidates_found" if candidates else "unavailable", sources=candidates,
            search_available=recording.approved_playback is None,
        )

    return app


app = create_app()
