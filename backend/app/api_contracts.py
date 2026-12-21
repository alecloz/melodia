from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, HttpUrl, StringConstraints, field_validator

from backend.app.agents.contracts import AgentContract, Country, EraRequest, MusicCategory, MusicEntity, Role, Year
from backend.app.catalog.repository import CatalogRecording, CatalogSource, PlaybackVerification


PlaybackProviderKey = Literal["bandcamp", "rutube", "youtube"]
AgentName = Role | Literal["factchecker"]
ResearchStatus = Literal["ok", "partial", "empty", "failed"]
TraceEventName = Literal[
    "agent_started", "agent_finished", "model_started", "model_finished",
    "tool_started", "tool_finished", "verification_started", "verification_finished",
]


class CatalogQuery(AgentContract):
    country_key: Country
    year: Year

    @field_validator("year", mode="before")
    @classmethod
    def parse_query_year(cls, value):
        if isinstance(value, str) and len(value) == 4 and value.isascii() and value.isdecimal():
            return int(value)
        return value


class HealthResponse(AgentContract):
    status: Literal["ok"] = "ok"


class CatalogResponse(EraRequest):
    recordings: list[CatalogRecording]


class PlaybackRequest(EraRequest):
    recording_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    excluded_providers: list[PlaybackProviderKey] = Field(default_factory=list, max_length=3)


class EraResearchRequest(EraRequest):
    recording_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] | None = None


class PlaybackCandidate(AgentContract):
    provider: PlaybackProviderKey
    media_type: Literal["audio", "video"]
    embed_url: HttpUrl
    source_url: HttpUrl
    duration_seconds: int | None = None
    thumbnail_url: HttpUrl | None = None
    verification: PlaybackVerification = "source_found"


class PlaybackResponse(AgentContract):
    recording_id: str
    title: str
    artist: str
    status: Literal["candidates_found", "unavailable"]
    sources: list[PlaybackCandidate]
    search_available: bool = True


class ExcludedMaterial(AgentContract):
    id: str
    reason: Literal["scope_mismatch", "context_limit", "missing_evidence", "missing_source"]


class ContextMaterial(AgentContract):
    evidence_id: str
    fragment: str
    source: CatalogSource
    music_entity: MusicEntity | None = None


class ResearchTarget(AgentContract):
    country_key: Country | None = None
    year: int
    work_id: str | None = None
    recording_id: str | None = None


class ContextMetadata(ResearchTarget):
    role: AgentName
    size_bytes: int
    selected_evidence_ids: list[str]
    selected_recording_ids: list[str]
    excluded: list[ExcludedMaterial]
    materials: list[ContextMaterial] = Field(default_factory=list)
    checked_claim_id: str | None = None
    checked_claim_role: Role | None = None
    recordings: list["ContextRecording"] = Field(default_factory=list)


class ContextRecording(AgentContract):
    recording_id: str
    title: str
    artist: str
    release_year: int


class FactcheckEntry(AgentContract):
    ref: int
    role: Role
    context_ref: str | None = None
    published_claim_id: str | None = None
    cited_evidence_ids: list[str]
    verdict_evidence_ids: list[str]
    verdict: Literal["supported", "contradicted", "insufficient"]
    status: str
    diagnostic_code: str | None = None


class TraceEvent(AgentContract):
    run_id: UUID
    role: AgentName
    event: TraceEventName
    status: str
    elapsed_ms: int
    run_elapsed_ms: int
    call_count: int
    diagnostic_code: str | None = None
    tool: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None
    provider_stage: str | None = None


class AgentStatus(AgentContract):
    role: Role
    status: str
    diagnostic_code: str | None = None
    model_calls: int
    tool_calls: int
    source_count: int = 0
    published_words: int = 0
    task: str = ""
    search_queries: list[str] = Field(default_factory=list)
    found_documents: int | None = None
    formed_claims: int = 0
    published_claims: int = 0
    blocked_claims: int = 0
    publication_diagnostic: str | None = None


class SupportingSource(AgentContract):
    evidence_id: str
    source: CatalogSource


class PublishedClaim(AgentContract):
    claim_id: str
    role: Role
    text: str
    recording_id: str | None = None
    music_entity: MusicEntity | None = None
    music_category: MusicCategory | None = None
    sources: list[SupportingSource]


class ResearchResponse(ResearchTarget):
    country: str | None = None
    run_id: UUID
    mode: str
    status: ResearchStatus
    verification_status: ResearchStatus
    recordings: list[CatalogRecording]
    published_claims: list[PublishedClaim]
    agents: list[AgentStatus]
    agent_trace: list[TraceEvent]
    context_inspector: list[ContextMetadata]
    factchecks: list[FactcheckEntry] = Field(default_factory=list)
    model_calls: int
    tool_calls: int
    blocked_claims: int
    verified_claims: int | None = None
    source_count: int = 0
    unavailable_sources: list[Role] = Field(default_factory=list)
    elapsed_ms: int
    token_usage: None = Field(default=None, description="Token usage is unavailable from the active adapter.")


class ErrorDetails(AgentContract):
    code: str
    message: str
    status: int
    run_id: UUID | None = None


class ErrorResponse(AgentContract):
    error: ErrorDetails
