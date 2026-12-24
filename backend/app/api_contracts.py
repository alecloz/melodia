from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, HttpUrl, StringConstraints, field_validator

from backend.app.agents.contracts import AgentContract, Country, EraRequest, EraYear, MusicCategory, MusicEntity, Role
from backend.app.catalog.repository import CatalogRecording, CatalogSource, PlaybackVerification


PlaybackProviderKey = Literal[
    "yandex", "zvuk", "local", "bandcamp", "rutube", "youtube"
]
LocalAudioUrl = Annotated[
    str,
    StringConstraints(pattern=r"^/api/music/local/[a-z0-9-]+[.]mp3$")
]
PlaybackUrl = HttpUrl | LocalAudioUrl

AgentName = Role | Literal["factchecker"]
ResearchStatus = Literal["ok", "partial", "empty", "failed"]
TraceEventName = Literal[
    "agent_started", "agent_finished", "model_started", "model_finished",
    "tool_started", "tool_finished", "verification_started", "verification_finished",
    "cache_hit", "cache_miss", "agent_preparing", "verification_preparing", "category_processed", "source_finished",
]
ResearchPart = Literal["all", "epoch", "music"]
CacheState = Literal["hit", "partial", "miss", "not_requested"]


class CatalogQuery(AgentContract):
    country_key: Country
    year: EraYear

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
    excluded_providers: list[PlaybackProviderKey] = Field(default_factory=list, max_length=6)
    failed_embeds: list[PlaybackUrl] = Field(default_factory=list, max_length=30)


class EraResearchRequest(EraRequest):
    recording_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] | None = None
    part: ResearchPart = "all"
    force_refresh: bool = False


class PlaybackCandidate(AgentContract):
    provider: PlaybackProviderKey
    media_type: Literal["audio", "video"]
    embed_url: PlaybackUrl
    source_url: PlaybackUrl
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
    saved_sources: bool = False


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
    generation_messages: list[dict[str, str]] = Field(default_factory=list)
    source_run_id: str | None = None
    diagnostic_origin: Literal["fresh", "cache"] | None = None
    generation_call: int | None = None
    generation_max_output_tokens: int | None = None
    judge_messages: list[dict[str, str]] = Field(default_factory=list)
    original_narrative: str | None = None
    reviewed_narrative: str | None = None
    review_status: str | None = None
    review_reason: str | None = None
    review_model_calls: int | None = None
    recordings: list["ContextRecording"] = Field(default_factory=list)


class ContextRecording(AgentContract):
    recording_id: str
    title: str
    artist: str
    release_year: int


class FactcheckEntry(AgentContract):
    publication_status: Literal["verified", "source_linked", "blocked"] = "blocked"
    ref: int
    role: Role
    context_ref: str | None = None
    published_claim_id: str | None = None
    cited_evidence_ids: list[str]
    verdict_evidence_ids: list[str]
    support_lines: list[int] = Field(default_factory=list)
    support_ids: list[str] = Field(default_factory=list)
    verdict: Literal["supported", "contradicted", "insufficient", "unverified"]
    status: str
    diagnostic_code: str | None = None
    stage: str | None = None
    checked_source_ids: list[str] = Field(default_factory=list)
    compound_group: int | None = None
    # Available to the backend debugger, excluded from SSE, cache, repr and API responses.
    checked_text: str | None = Field(default=None, exclude=True, repr=False)
    verdict_reason: str | None = Field(default=None, exclude=True, repr=False)


class TraceEvent(AgentContract):
    run_id: UUID
    role: AgentName | None = None
    event: TraceEventName
    status: str
    elapsed_ms: int
    run_elapsed_ms: int
    call_count: int
    diagnostic_code: str | None = None
    tool: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    finish_reason: str | None = None
    provider_stage: str | None = None
    provider_request_id: str | None = None
    provider_model: str | None = None
    provider_http_status: int | None = None
    cache_scope: Literal["epoch", "music"] | None = None
    category_role: Role | None = None
    claims: list["PublishedClaim"] | None = None
    narrative: "PublishedNarrative | None" = None
    research_ms: int | None = None
    verification_ms: int | None = None
    queue_ms: int | None = None
    provider_ms: int | None = None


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
    discovered_urls: list[HttpUrl] = Field(default_factory=list)
    received_urls: list[HttpUrl] = Field(default_factory=list)
    source_issues: dict[str, str] = Field(default_factory=dict)
    search_coverage: list[str] = Field(default_factory=list)
    provider_counts: dict[str, int] = Field(default_factory=dict)
    missing_topics: list[str] = Field(default_factory=list)
    search_stop_reason: str | None = None
    search_providers: list[str] = Field(default_factory=list)
    external_search_calls: int = 0
    fallback_reason: str | None = None
    evidence_cache: str = "skipped"
    search_cache: str = "skipped"
    saved_evidence: int = 0
    search_ms: int = 0
    original_run_id: str | None = None
    original_metrics: dict[str, int] = Field(default_factory=dict)
    fragment_count: int = 0
    refinement_reason: str | None = None
    refinement_added: int = 0
    search_shortfall: str | None = None
    duplicate_count: int = 0
    creation_words: int = 0
    quality_codes: list[str] = Field(default_factory=list)
    generated_texts: list[str] = Field(default_factory=list, exclude=True, repr=False)
    formed_claims: int = 0
    published_claims: int = 0
    blocked_claims: int = 0
    publication_diagnostic: str | None = None
    origin: Literal["research", "cache"] = "research"


class SupportingSource(AgentContract):
    evidence_id: str
    source: CatalogSource


class PublishedClaim(AgentContract):
    publication_status: Literal["verified", "source_linked"]
    claim_id: str
    role: Role
    text: str
    recording_id: str | None = None
    music_entity: MusicEntity | None = None
    music_category: MusicCategory | None = None
    sources: list[SupportingSource]
    origin: Literal["research", "cache"] = "research"


class PublishedNarrative(AgentContract):
    role: Role
    text: str
    review_status: Literal["model_reviewed", "unchecked"]
    review_reason: str | None = None
    sources: list[SupportingSource] = []
    recording_id: str | None = None
    origin: Literal["fresh", "cache"] = "fresh"


class ContextCacheMetrics(AgentContract):
    epoch: CacheState
    music: CacheState
    avoided_agents: int
    planned_roles: list[Role]
    ready_roles: list[Role] = Field(default_factory=list)
    snapshot_only: bool = False


class TokenUsage(AgentContract):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    measured_calls: int
    complete: bool | None = None


class ResearchTiming(AgentContract):
    ttfvr_ms: int | None = None
    total_ms: int
    outcome: str


class ResearchResponse(ResearchTarget):
    country: str | None = None
    run_id: UUID
    mode: str
    status: ResearchStatus
    verification_status: ResearchStatus
    recordings: list[CatalogRecording]
    published_claims: list[PublishedClaim]
    narratives: list[PublishedNarrative] = []
    agents: list[AgentStatus]
    agent_trace: list[TraceEvent]
    context_inspector: list[ContextMetadata]
    factchecks: list[FactcheckEntry] = Field(default_factory=list)
    model_calls: int
    tool_calls: int
    blocked_claims: int
    verified_claims: int | None = None
    formed_claims: int = 0
    contradicted_claims: int = 0
    insufficient_claims: int = 0
    technical_errors: int = 0
    source_linked_claims: int = 0
    source_count: int = 0
    unavailable_sources: list[Role] = Field(default_factory=list)
    elapsed_ms: int
    token_usage: TokenUsage | None = None
    context_cache: ContextCacheMetrics | None = None
    timing: ResearchTiming | None = None


class ErrorDetails(AgentContract):
    code: str
    message: str
    status: int
    run_id: UUID | None = None


class ErrorResponse(AgentContract):
    error: ErrorDetails
    timing: ResearchTiming | None = None
