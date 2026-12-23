"""Conservative checks for music claims before and after the semantic verdict."""

import re

from backend.app.agents.contracts import Claim, ClassicalScope, ResearchScope


ALBUM = re.compile(r"\b(?:альбом\w*|album\w*)\b", re.IGNORECASE)
TRACK = re.compile(r"\b(?:песн\w*|композиц\w*|трек\w*|сингл\w*|song\w*|track\w*|single\w*)\b", re.IGNORECASE)
LATER_MILESTONE = re.compile(
    r"\b(?:премьер\w*|впервые|вышл[аои]?|выпущен\w*|релиз\w*|чарт\w*|хит-парад\w*|"
    r"premier\w*|first performed|releas\w*|chart\w*)\b",
    re.IGNORECASE,
)
CREATIVE_WORK = re.compile(
    r"\b(?:напис\w*|сочин\w*|автор\w*|аранжир\w*|аранжиров\w*|партии|студи\w*|"
    r"запис\w*|вдохнов\w*|замыс\w*|writ\w*|wrote|compos\w*|arrang\w*|studio|record\w*|inspir\w*)\b",
    re.IGNORECASE,
)
WRITING_YEAR = re.compile(r"\b(?:написан\w*|сочин[её]н\w*|composed|written)\s+(?:в|in)\s+([12]\d{3})\b", re.IGNORECASE)
RECORDING_YEAR = re.compile(r"\b(?:записан\w*|recorded)\s+(?:в|in)\s+([12]\d{3})\b", re.IGNORECASE)
ATTRIBUTION = re.compile(r"\b(?:(?:по|согласно)\s+(?:словам|воспоминаниям|версии|мнению|свидетельству)|вспомина\w*|рассказыва\w*|"
                         r"утверждал\w*|предполож\w*|возможно|according to|recalled|suggested|may have)\b", re.IGNORECASE)
MOTIVE = re.compile(r"\b(?:иде[яюи]|замыс\w*|назван\w*|вдохнов\w*|inspir\w*|idea|title)\b", re.IGNORECASE)
EXPLICIT_CATEGORIES = {
    "premiere": re.compile(r"\b(?:впервые\s+(?:исполн\w*|сыгра\w*|прозвуч\w*)|first\s+performed)\b", re.IGNORECASE),
    "release": re.compile(r"\b(?:выпущен\w*|опубликован\w*|выш(?:ла|ло|ли|ел)|released|published)\b", re.IGNORECASE),
    "popularity": re.compile(r"\b(?:вош[её]л[аои]?\s+в\s+хит-парад|"
                             r"вошла\s+в\s+хит-парад|возглав\w*\s+чарт|topped\s+the\s+chart)\b", re.IGNORECASE),
    "composition_creation": re.compile(
        r"\b(?:иде[юяи]\b[^.!?\n]{0,80}\b(?:подсказ\w*|предлож\w*)|"
        r"аранжировк\w*\s+(?:менял\w*|неоднократно\s+подвергал\w*))\b", re.IGNORECASE,
    ),
}


def music_claim_issue(claim: Claim, request: ResearchScope, recordings: dict) -> str | None:
    category, entity = claim.music_category, claim.music_entity
    if category is None or entity is None:
        return "MUSIC_CLASSIFICATION_MISSING"
    classical = isinstance(request, ClassicalScope)
    if classical:
        if entity != "classical_work" or claim.recording_id:
            return "MUSIC_ENTITY_MISMATCH"
    elif claim.recording_id not in recordings or entity not in {"composition", "recording", "album"}:
        return "MUSIC_ENTITY_MISMATCH"

    album_context = category == "album_context"
    if album_context != (entity == "album"):
        return "MUSIC_CATEGORY_MISMATCH"
    if album_context and (not ALBUM.search(claim.text) or not TRACK.search(claim.text)):
        return "MUSIC_ENTITY_MISMATCH"
    if not classical and ALBUM.search(claim.text) and not TRACK.search(claim.text):
        return "MUSIC_ENTITY_MISMATCH"
    if category == "composition_creation" and entity == "recording":
        return "MUSIC_CATEGORY_MISMATCH"
    if category == "recording_process" and entity == "composition":
        return "MUSIC_CATEGORY_MISMATCH"
    if category != "album_context":
        explicit = {stage for stage, pattern in EXPLICIT_CATEGORIES.items() if pattern.search(claim.text)}
        if explicit - {category}:
            return "MUSIC_CATEGORY_MISMATCH"
    if category in {"composition_creation", "recording_process"} and LATER_MILESTONE.search(
        claim.text
    ) and not CREATIVE_WORK.search(claim.text):
        return "MUSIC_CATEGORY_MISMATCH"
    return None


def has_music_subject_evidence(claim: Claim, request: ResearchScope, evidence: list[dict]) -> bool:
    if isinstance(request, ClassicalScope):
        return any(item.get("music_entity") == "classical_work" and item.get("work_id") == request.work_id for item in evidence)
    # Album and artist pages can complement a song source, but can't identify the track by themselves.
    return any(
        item.get("music_entity") in {"composition", "recording"} and item.get("music_recording_id") == claim.recording_id
        for item in evidence
    )


def music_evidence_issue(claim: Claim, request: ResearchScope, evidence: list[dict]) -> str | None:
    if not has_music_subject_evidence(claim, request, evidence):
        return "MISSING_MUSIC_SUBJECT_EVIDENCE"
    subject = "classical_work" if isinstance(request, ClassicalScope) else "composition"
    fragments = [item["fragment"] for item in evidence if item.get("music_entity") in {subject, "recording"}]
    milestone = {"composition_creation": WRITING_YEAR, "recording_process": RECORDING_YEAR}.get(claim.music_category)
    if milestone:
        claimed_years = set(milestone.findall(claim.text))
        cited_years = {year for fragment in fragments for year in milestone.findall(fragment)}
        if len(claimed_years) == len(cited_years) == 1 and claimed_years != cited_years:
            return "MUSIC_MILESTONE_DATE_MISMATCH"
    if claim.music_category in {"composition_creation", "recording_process"} and not ATTRIBUTION.search(claim.text):
        lines = [line for fragment in fragments for line in fragment.splitlines() if CREATIVE_WORK.search(line)]
        if lines and all(ATTRIBUTION.search(line) for line in lines):
            return "MUSIC_ATTRIBUTION_MISSING"
    if claim.music_category == "composition_creation" and MOTIVE.search(claim.text) and not ATTRIBUTION.search(claim.text):
        lines_about_motive = [line for fragment in fragments for line in fragment.splitlines() if MOTIVE.search(line)]
        if lines_about_motive and all(ATTRIBUTION.search(line) for line in lines_about_motive):
            return "MUSIC_ATTRIBUTION_MISSING"
    return None
