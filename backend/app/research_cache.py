from contextlib import closing
import json

from pydantic import Field, ValidationError

from backend.app.agents.contracts import AgentContract, EraRequest, ResearchScope, Role
from backend.app.agents.graph import ACTIVE_ROLES
from backend.app.agents.factcheck_contract import factcheck_mode, TECHNICAL
from backend.app.api_contracts import ContextMaterial, FactcheckEntry, PublishedClaim, PublishedNarrative, ResearchResponse
from backend.app.catalog.repository import CatalogRepository


from backend.app.agents import history_profile


CONTEXT_VERSION = "epoch-music-6"
DIRECT_EPOCH_SCOPE_VERSION = "epoch-scope-1"
MUSIC_SOURCE_VERSION = "song-sources-6"
VERIFICATION_VERSION = "narrative-review-1"
EPOCH_ROLES = tuple(role for role in ACTIVE_ROLES if role != "musicologist")


class VerifiedRole(AgentContract):
    review_policy: str | None = None
    status: str
    run_id: str | None = None
    providers: list[str] = Field(default_factory=list)
    queries: list[str] = Field(default_factory=list)
    metrics: dict[str, int] = Field(default_factory=dict)
    complete: bool
    narrative: PublishedNarrative | None = None
    claims: list[PublishedClaim]
    checks: list[FactcheckEntry]
    materials: list[ContextMaterial]

    def matches(self, role: Role, recording_id: str | None) -> bool:
        if self.narrative is not None:
            narrative = self.narrative
            materials = {
                material.evidence_id: material.source
                for material in self.materials
            }
            return (
                bool(narrative.text.strip())
                and narrative.role == role
                and narrative.recording_id == (
                    recording_id if role == "musicologist" else None
                )
                and narrative.review_status in {
                    "model_reviewed", "unchecked"
                }
                and all(
                    materials.get(source.evidence_id) == source.source
                    for source in narrative.sources
                )
            )

        checks = {check.published_claim_id: check for check in self.checks}
        materials = {material.evidence_id: material.source for material in self.materials}
        return bool(self.claims) and all(
            claim.role == role
            and claim.recording_id == (recording_id if role == "musicologist" else None)
            and (role == "musicologist" or (claim.music_entity is None and claim.music_category is None))
            and claim.sources
            and all(materials.get(source.evidence_id) == source.source for source in claim.sources)
            and (check := checks.get(claim.claim_id)) is not None
            and check.role == role
            and check.publication_status == claim.publication_status
            and ((claim.publication_status == "verified" and check.verdict == "supported"
                  and check.status == "ok" and not check.diagnostic_code)
                 or (factcheck_mode() == "balanced" and claim.publication_status == "source_linked"
                     and check.verdict == "unverified" and check.diagnostic_code in TECHNICAL - {"SOURCE_MISSING"}
                     and check.status in {"timeout", "error", "invalid"}))
            and set(check.verdict_evidence_ids) == {source.evidence_id for source in claim.sources}
            and set(check.verdict_evidence_ids).issubset(check.cited_evidence_ids)
            for claim in self.claims
        )



# Keep old snapshots and isolate the changed role by a context version.
def _history_cache_rows(repository, owner, era, recording_id, context_version,
                        verification_version, *, music_version=None):
    rows = repository.verified_research(
        owner, era, recording_id, context_version, verification_version,
        music_version=music_version,
    )
    if not history_profile.modern_history(era, "historian"):
        return rows
    history = repository.verified_research(
        owner, era, recording_id, context_version + ":" + history_profile.VERSION,
        verification_version, music_version=music_version,
    )
    return [row for row in rows if row[0] != "historian"] + [
        row for row in history if row[0] == "historian"
    ]


def _store_history_cache(repository, owner, era, context_version,
                         verification_version, entries, started_at, *, music_version=None):
    if not history_profile.modern_history(era, "historian"):
        return repository.store_verified_research(
            owner, era, context_version, verification_version, entries, started_at,
            music_version=music_version,
        )
    history = [entry for entry in entries if entry[1] == "historian"]
    other = [entry for entry in entries if entry[1] != "historian"]
    if other:
        repository.store_verified_research(
            owner, era, context_version, verification_version, other, started_at,
            music_version=music_version,
        )
    if history:
        repository.store_verified_research(
            owner, era, context_version + ":" + history_profile.VERSION,
            verification_version, history, started_at, music_version=music_version,
        )


def _epoch_context_version(era: ResearchScope, direct: bool) -> str:
    if direct and isinstance(era, EraRequest):
        return f"{CONTEXT_VERSION}:{DIRECT_EPOCH_SCOPE_VERSION}"
    return CONTEXT_VERSION


def load_verified(
    repository: CatalogRepository, owner: str, era: ResearchScope,
    recording_id: str | None, *, direct: bool = False,
):
    snapshots = {}
    for role, payload in _history_cache_rows(
        repository, owner, era, recording_id or getattr(era, "work_id", None),
        _epoch_context_version(era, direct), f"{VERIFICATION_VERSION}:{factcheck_mode()}",
        music_version=f"{CONTEXT_VERSION}:{MUSIC_SOURCE_VERSION}",
    ):
        try:
            snapshot = VerifiedRole.model_validate_json(payload)
        except ValidationError:
            continue
        if (snapshot.narrative is not None
                and snapshot.narrative.review_status == "unchecked"
                and snapshot.review_policy != 'a635-editorial-review-1'):
            continue
        if snapshot.matches(role, recording_id):
            snapshots[role] = snapshot
    return snapshots


def save_verified(
    repository: CatalogRepository, owner: str, era: ResearchScope, recording_id: str | None,
    result: ResearchResponse, started_at: int, *, direct: bool = False,
):
    entries = []
    epoch_context_version = _epoch_context_version(era, direct)
    history = result.model_dump(mode="json", exclude={"recordings"})
    # Private diagnostics are archived separately from the verified replay payload.
    history["drafts"] = {agent.role: agent.generated_texts for agent in result.agents}
    history["checked_texts"] = {check.ref: check.checked_text for check in result.factchecks}
    with closing(repository._connect()) as db, db:
        db.execute("INSERT OR IGNORE INTO research_runs VALUES (?,?,?,?,?)", (
            owner, str(result.run_id), started_at,
            f"{epoch_context_version}:{MUSIC_SOURCE_VERSION}:{VERIFICATION_VERSION}:{factcheck_mode()}",
            json.dumps(history, ensure_ascii=False),
        ))
    for agent in result.agents:
        role = agent.role
        music_key = recording_id or getattr(era, "work_id", None)
        if role == "musicologist" and music_key is None:
            continue
        claims = [claim for claim in result.published_claims if claim.role == role]
        narrative = next(
            (item for item in result.narratives if item.role == role),
            None,
        )
        if not claims and narrative is None:
            continue
        claim_ids = {claim.claim_id for claim in claims}
        checks = [check for check in result.factchecks if check.role == role]
        approved_checks = [
            check.model_copy(update={"context_ref": None, "cited_evidence_ids": check.verdict_evidence_ids})
            for check in checks if check.published_claim_id in claim_ids
        ]
        approved_ids = {
            source.evidence_id
            for claim in claims
            for source in claim.sources
        }
        if narrative is not None:
            approved_ids.update(
                source.evidence_id for source in narrative.sources
            )
        materials = {
            material.evidence_id: material
            for context in result.context_inspector
            if context.role == role
            for material in context.materials
            if material.evidence_id in approved_ids
        }
        snapshot = VerifiedRole(
            run_id=str(result.run_id), providers=agent.search_providers, queries=agent.search_queries,
            metrics={"search_ms": agent.search_ms, "external_search_calls": agent.external_search_calls,
                     "model_calls": agent.model_calls, "tool_calls": agent.tool_calls},
            status=agent.status,
            complete=bool(approved_checks) or (
                narrative is not None and bool(narrative.text.strip())
            ),
            narrative=narrative,
            claims=claims, checks=approved_checks, materials=list(materials.values()),
        )
        if snapshot.matches(role, recording_id):
            entries.append((music_key if role == "musicologist" else "", role, snapshot.model_copy(update={"review_policy": 'a635-editorial-review-1'}).model_dump_json()))
    _store_history_cache(
        repository, owner, era, epoch_context_version, f"{VERIFICATION_VERSION}:{factcheck_mode()}", entries, started_at,
        music_version=f"{CONTEXT_VERSION}:{MUSIC_SOURCE_VERSION}",
    )
