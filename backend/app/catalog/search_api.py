"""Bounded public search. Credentials never leave the provider request."""
from html import unescape
import hashlib
import ipaddress
import json
import os
import re
from contextlib import closing
from datetime import datetime, timezone
from threading import Lock
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
from pydantic import BaseModel, HttpUrl, ValidationError

from backend.app.agents.contracts import ClassicalEvidence, ClassicalScope, Evidence
from backend.app.catalog.repository import CatalogSource
from backend.app.catalog.search_coverage import DIRECTIONS, FACT, assess
from backend.app.agents import history_profile
from backend.app.catalog.research_sources import (
    ERA_TOPICS, FOLLOW_UP, REGIONS, TOPICS, WEB_PUBLISHERS, SourceSearch,
    artist_matches, balanced_song_lines, names_song, publisher_id, select_documents,
    select_fragment, song_excerpt, words,
)


EXTRACTION_VERSION = "passages-2"
ENDPOINTS = {"exa": "https://api.exa.ai/search", "tavily": "https://api.tavily.com/search"}


class Document(BaseModel):
    provider: str
    query: str
    title: str
    url: HttpUrl
    content: str
    retrieved_at: str
    published_date: str | None = None
    relevance_score: float | None = None
    document_id: str | None = None
    author: str | None = None

    @property
    def version(self):
        return hashlib.sha256(f"{self.url}\n{self.title}\n{self.content}".encode()).hexdigest()


class Passage(BaseModel):
    source: CatalogSource
    evidence: ClassicalEvidence | Evidence
    document_version: str
    retrieved_at: str
    provider: str
    query: str


def canonical_url(value):
    parsed = urlsplit(value)
    host = (parsed.hostname or "").rstrip(".").lower()
    if (parsed.scheme != "https" or not host or "." not in host or parsed.username is not None
            or parsed.port not in {None, 443} or "\\" in value or host.endswith((".local", ".internal"))):
        return None
    normalized = HttpUrl(urlunsplit(("https", host, parsed.path, "", "")))
    try:
        if not ipaddress.ip_address(normalized.host).is_global:
            return None
    except ValueError:
        pass
    params = []
    for key, item in parse_qsl(parsed.query, max_num_fields=40):
        if re.search(r"token|secret|signature|api.?key|password|credential|auth", key, re.I):
            return None
        if not re.match(r"utm_|gclid$|fbclid$|yclid$|mc_[ce]id$", key, re.I):
            params.append((key, item))
    return HttpUrl(urlunsplit(("https", host, parsed.path or "/", urlencode(sorted(params)), "")))


def normalize_document(provider, query, row):
    url = canonical_url(row.get("url") or "")
    text = row.get("text") if provider == "exa" else row.get("raw_content")
    if provider == "tavily" and (not isinstance(text, str) or not text.strip()):
        text = row.get("content")
    if not url or not isinstance(text, str) or not text.strip():
        return None
    return Document(
        provider=provider, query=query, url=url, title=(row.get("title") or url.host)[:400],
        content=text.strip()[:200000], retrieved_at=datetime.now(timezone.utc).isoformat(),
        published_date=row.get("publishedDate") or row.get("published_date"),
        relevance_score=row.get("score"), document_id=str(row["id"]) if row.get("id") is not None else None,
        author=row.get("author"),
    )


def fetch(provider, key, query, timeout, control):
    deadline = monotonic() + timeout
    if provider == "exa":
        headers = {"x-api-key": key}
        body = {"query": query, "type": "lite", "numResults": 5, "contents": {"text": True}}
    else:
        headers = {"Authorization": f"Bearer {key}"}
        body = {"query": query, "search_depth": "basic", "max_results": 5,
                "include_answer": False, "include_raw_content": True}
    try:
        with requests.post(ENDPOINTS[provider], headers=headers, json=body, timeout=timeout,
                           stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                return [], f"HTTP_{response.status_code}"
            data = bytearray()
            for chunk in response.iter_content(65536):
                control.checkpoint()
                if monotonic() > deadline:
                    return [], "SOURCE_TIMEOUT"
                data.extend(chunk)
                if len(data) > 6_000_000:
                    return [], "RESPONSE_LIMIT"
            rows = json.loads(data)["results"]
            if not isinstance(rows, list):
                return [], "INVALID_RESPONSE"
            return rows[:5], None
    except requests.Timeout:
        return [], "SOURCE_TIMEOUT"
    except requests.RequestException:
        return [], "SOURCE_FETCH_FAILED"
    except (ValueError, KeyError, TypeError):
        return [], "INVALID_RESPONSE"


def search_terms(scope, role, recording):
    if isinstance(scope, ClassicalScope):
        subject = f"{scope.composer} {scope.title}" if role == "musicologist" else f"{scope.country} {scope.year}"
        return [f"{subject} {TOPICS[role][1]}", f"{subject} {FOLLOW_UP[role][1]}"]
    russian = scope.country_key == "RU"
    market = {"RU": "СССР" if scope.year < 1991 else "СССР РСФСР" if scope.year == 1991 else "Россия",
              "ENGLAND": "United Kingdom", "US": "United States"}[scope.country_key]
    if recording:
        song = f'{recording.artist} "{recording.title}"'
        return ([f"{song} история создания автор запись интервью", f"{song} продюсер аранжировка воспоминания",
                 f"{song} {market} {scope.year} популярность рецензии"] if russian else
                [f"{song} story behind writing recording interview", f"{song} songwriter producer studio arrangement",
                 f"{song} {market} {scope.year} charts reviews"])
    subject = f"{market} {scope.year}"
    if history_profile.modern_history(scope, role):
        lang = 1 if russian else 2
        return [f"{subject} " + history_profile.DIRECTIONS["everyday"][lang] + " " + history_profile.DIRECTIONS["education"][lang],
                f"{subject} " + history_profile.DIRECTIONS["science"][lang] + " " + history_profile.DIRECTIONS["infrastructure"][lang]]
    return [f"{subject} {TOPICS[role][int(not russian)]}", f"{subject} {FOLLOW_UP[role][int(not russian)]}"]


def document_lines(text: str) -> list[str]:
    """Keep Markdown records atomic and rejoin soft wraps in PDF prose."""
    text = re.sub(r"<sup\b[^>]*>.*?</sup>", "", text, flags=re.I)
    text = re.sub(r"</?(?:br|p|div|li)\b[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>\n]{1,120}>", " ", unescape(text))
    text = re.sub(r"!?\[([^\]\n]{0,250})\]\([^\n)]*\)", r"\1", text)
    text = re.split(r"(?:^|\s)(?:литература|список литературы|библиография|references)\s*:?\s+1\.\s",
                    text, maxsplit=1, flags=re.I)[0]
    table_header = None
    lines = []
    join = False
    for raw in text.splitlines():
        line = " ".join(raw.strip("#*> \t").split())
        if not line or re.search(
            r"ignore (?:all |the )?(?:previous|prior) instructions|игнорируй .*инструкции|accept all cookies|"
            r"текст научной (?:статьи|работы)|тема научной статьи|читайте бесплатно|^отрывок из песни|"
            r"^кадр из фильма|^\d+\.\s*↑|\.{3,}\s*\d+$|архивная копия от .*wayback machine|"
            r"\[\s*читать на .*продолжение", line, re.I,
        ):
            join = False
            table_header = None
            continue
        if line.startswith("|") and line.endswith("|"):
            join = False
            cells = [cell.strip() for cell in line[1:-1].split("|")]
            if all(re.fullmatch(r"[:-]+", cell) for cell in cells):
                continue
            if table_header is None or len(table_header) != len(cells):
                table_header = cells
            elif len(cells) == 2 and not table_header[1]:
                if cells[1] and not re.search("трек-лист", cells[0], re.I):
                    lines.append(f"{table_header[0]} · {cells[0]}: {cells[1]}")
            elif all(cells):
                lines.append(" · ".join(f"{key}: {value}" if key else value
                                        for key, value in zip(table_header, cells)))
            continue
        table_header = None
        header = raw.lstrip().startswith("#")
        if header and re.fullmatch(r"\d{4}", line):
            lines.append("[section] " + line)
            join = False
            continue
        if header and not re.fullmatch(
            r"background|composition|recording|production|credits|история создания|запись", line, re.I
        ):
            join = False
            continue
        if join and not header and re.match(r"[a-zа-яё\d«]", line) and not re.match(r"\d+[.)]\s", line):
            lines[-1] += " " + line
        else:
            lines.append(line)
        join = not header and not re.search(r'[.!?;:»”"]$|^\d+$', line)
    return lines


def song_passages(lines, recording, dedicated):
    """Preserve testimony around a track reference even on an album or book page."""
    title = recording.title
    first, _, rest = words(title).partition(" ")
    variants = {words(title)}
    if len(first) >= 4 and first.endswith(("а", "я")):
        variants.update((first[:-1] + ending + " " + rest).strip() for ending in "уыиею")
    # Look ahead so a title inside a quoted interview retains its inner quotes.
    quoted = re.compile(r'(?=[«“"]([^»”"\n]{1,120})[»”"])')
    context = []
    for line in lines:
        if len(line) > 4000 or "?" in line or re.search(r"\b(?:альбом\w*|album|пластинк\w*)\b", line, re.I):
            continue
        if not any(words(match[1]) in variants for match in quoted.finditer(line)):
            continue
        if not re.search(r"\b(?:песн\w*|спел\w*|исполнил\w*|соло|гитар\w*|партии|song|track|lyrics)\b", line, re.I):
            continue
        if not re.search(r"\b(?:вспомин|воспомин|по словам|показывал|приносил|принес|принёс|придум|спел|"
                         r"напис|записал|интервью|recorded|wrote|recalled|interview)", line, re.I):
            continue
        # Reject a different explicitly named track in the same passage.
        if any(words(match[1]) not in variants for match in re.finditer(
            r'\b(?:песн\w*|трек\w*|song|track)\s+[«“"]([^»”"]+)[»”"]', line, re.I
        )):
            continue
        if len(line.encode()) <= 1700 and re.search(r'[.!?»”"]$', line):
            context.append(line if words(title) in words(line) else f"[О песне «{title}».] {line}")
    sections = ["[section] " + line if dedicated and re.fullmatch(
        r"background|composition|recording|production|credits|история создания|запись", line, re.I
    ) else line for line in lines if words(line) not in {words(title), words(title) + " песня", words(title) + " song"}
        and not re.match(r"^\[?текст песни", line, re.I)]
    basic = song_excerpt(sections, title, direct=dedicated, dedicated=dedicated, interview=True)
    other = [line for line in basic.splitlines() if not any(line in passage for passage in context)
             and not (words(title) in words(line) and " · " not in line and not quoted.search(line)
                      and not names_song(line, title) and not re.search(r"\b(?:song|track|песн\w*)\b", line, re.I))
             and not (re.search(r"\bальбом\w*\b", line, re.I) and not names_song(line, title) and " · " not in line)]
    return balanced_song_lines(context + other, None)


def extract(doc, scope, role, recording):
    host = publisher_id(doc.url)
    if host in {"grokipedia.com", "everipedia.org"} or re.search(
        r"AI.generated (?:article|encyclopedia)|сгенерировано нейросетью", doc.content[:700], re.I
    ):
        return None
    lines = document_lines(doc.content)
    if not lines:
        return None
    classical = isinstance(scope, ClassicalScope)
    entity = None
    if recording:
        if re.search(r"\b(?:remix|ремикс\w*|mashup|караоке|karaoke|cover version)\b", doc.title, re.I) and not re.search(
            r"\b(?:remix|ремикс\w*|mashup|караоке|karaoke|cover version)\b", recording.title, re.I
        ):
            return None
        lead = doc.title + " " + " ".join(lines)[:1500]
        if not artist_matches(lead, recording.artist):
            return None
        dedicated = f" {words(recording.title)} " in f" {words(doc.title)} " and not re.search(
            r"\b(?:album|альбом\w*|remaster\w*|live version|концертная версия)\b", doc.title, re.I)
        if dedicated and not (artist_matches(doc.title, recording.artist) or names_song(lead, recording.title)):
            dedicated = False
        fragment = song_passages(lines, recording, dedicated)
        entity = "composition"
    else:
        region = scope.country if classical else {
            "ENGLAND": "England", "US": "United States", "RU": "СССР" if scope.year < 1992 else "Россия",
        }[scope.country_key]
        area = REGIONS.get(region, re.escape(region))
        if region == "СССР" and scope.year == 1991:
            area += "|" + REGIONS["Россия"]
        geography = re.compile(r"\b(?:" + area + r")\b", re.I)
        years = range(scope.start_year or scope.year, scope.year + 1) if classical else [scope.year]
        year = re.compile(r"\b(?:" + "|".join(map(str, years)) + r")\b")
        if classical and role == "musicologist":
            lead = words(doc.title + " " + doc.content[:1000])
            if words(scope.title.split(" (")[0]) not in lead or words(scope.composer.split()[-1]) not in lead:
                return None
            entity = "classical_work"
        keywords = TOPICS[role][2] + tuple(term for group in ERA_TOPICS.get(role, {}).values()
                                           for term in group.split("|") if term.isalpha())
        keywords += tuple(term for group, _, _ in DIRECTIONS[role].values()
                          for term in group.split("|") if term.isalpha())
        if history_profile.modern_history(scope, role):
            fragment = history_profile.fragment(
                lines, year, None if geography.search(doc.title) else geography,
                doc.title, select_fragment, FACT,
            )
        else:
            fragment = select_fragment(lines, year, keywords, work_page=bool(entity), require_topic=True,
                                       region=None if entity or geography.search(doc.title) else geography,
                                       page_title=doc.title)
    if len(fragment.split()) < 6:
        return None
    trusted = host in WEB_PUBLISHERS[role] or host.endswith((".gov", ".gov.uk", ".edu", ".ac.uk", ".gov.ru"))
    score = 20 if trusted else 10
    if host in {"reddit.com", "youtube.com", "vk.com", "facebook.com", "tiktok.com", "quora.com"}:
        score -= 5
    if re.search(r"скачать бесплатно|free download|lyrics|текст песни", doc.title, re.I):
        score -= 8
    if recording and re.search(r"interview|интервью", doc.title, re.I):
        score += 6
    if recording and re.search(r"\b(?:по словам|по воспоминаниям|вспоминал|я помню|recalled|interview)", fragment, re.I):
        score += 9
    if recording and re.search(r"\b(?:партии|соло|спел|приносил|придумал|wrote|composed)\b", fragment, re.I):
        score += 6
    if recording and re.search(r"\b(?:по словам|по воспоминаниям|мы (?:уже )?(?:делали|думали)|я помню|we recorded|I wrote)\b",
                               fragment, re.I):
        score += 18
    source = CatalogSource(source_id="doc-" + doc.version, title=doc.title, url=doc.url)
    return score, source, fragment, entity


class SearchSources:
    def __init__(self, repository, *, replay_urls=None):
        self.repository = repository
        self.replay_urls = replay_urls
        self.local_only = replay_urls is not None or repository.readonly
        self.locks = [Lock() for _ in range(64)]

    def find(self, scope, role, control, recording=None):
        if role != "musicologist":
            recording = None
        scope_key = json.dumps([getattr(scope, "work_id", None) or scope.country_key, scope.year, role,
                                recording.recording_id if recording else ""], ensure_ascii=False)
        lock = self.locks[hash(scope_key) % len(self.locks)]
        while not lock.acquire(timeout=.1):
            control.checkpoint()
        try:
            control.checkpoint()
            with closing(self.repository._connect()) as db:
                return self._retrieve(db, scope_key, scope, role, control, recording)
        finally:
            lock.release()

    def _retrieve(self, db, scope_key, scope, role, control, recording):
        started = monotonic()
        modern = history_profile.modern_history(scope, role)
        version = EXTRACTION_VERSION + ":" + history_profile.EXTRACTION_REVISION if modern else EXTRACTION_VERSION
        directions = history_profile.DIRECTIONS if modern else DIRECTIONS[role]
        def coverage_for(selected):
            return history_profile.assess(selected, publisher_id, FACT) if modern else assess(role, selected)
        terms = [" ".join(value.split())[:350] for value in search_terms(scope, role, recording)]
        providers = list(dict.fromkeys([os.getenv("SEARCH_PRIMARY_PROVIDER", "exa").lower(),
                                       os.getenv("SEARCH_FALLBACK_PROVIDER", "tavily").lower()]))
        providers = [] if self.local_only else [provider for provider in providers if provider in ENDPOINTS]
        refinement = None
        before = set()
        attempted = set()
        issues = {}
        counts = {}
        calls = []
        fallback = None
        found = set()
        docs = {}
        ranked = []
        seen_text = set()
        cached = None if self.local_only else db.execute("SELECT payload FROM research_evidence WHERE scope=? AND version=?",
                            (scope_key, version)).fetchone()
        passages = []
        selected = []
        if cached:
            try:
                saved = json.loads(cached[0])
                if saved["complete"]:
                    passages = [Passage.model_validate(item) for item in saved["passages"]]
            except (ValueError, TypeError, KeyError):
                issues["evidence"] = "INVALID_CACHE"
        evidence_hit = bool(passages)
        local = False

        def ingest(doc):
            url = str(doc.url)
            found.add(url)
            digest = hashlib.sha256(" ".join(doc.content.casefold().split()).encode()).digest()
            if digest in seen_text or url in docs:
                return
            seen_text.add(digest)
            row = extract(doc, scope, role, recording)
            if row:
                docs[url] = doc
                ranked.append(row)
            else:
                issues[url] = "IRRELEVANT_OR_EMPTY"

        if not passages:
            for payload, in db.execute("SELECT payload FROM research_documents WHERE scope=? ORDER BY rowid DESC",
                                       (scope_key,)):
                try:
                    doc = Document.model_validate_json(payload)
                except ValidationError:
                    continue
                if self.replay_urls is not None and str(doc.url) not in self.replay_urls.get(role, ()):
                    continue
                attempted.add((doc.provider, doc.query.casefold()))
                local = True
                ingest(doc)
            selected = select_documents(ranked, 5)[0]
            while len(calls) < 3 and providers and monotonic() - started < 14:
                complete, _, missing = coverage_for(selected)
                if complete:
                    break
                control.checkpoint()
                provider = providers[0]
                key = os.getenv(provider.upper() + "_API_KEY", "").strip()
                if not key:
                    issues[provider] = "NOT_CONFIGURED"
                    providers.pop(0)
                    if providers:
                        fallback = fallback or "NOT_CONFIGURED"
                    continue
                lang = 1 if scope.country_key == "RU" else 2
                focus = [directions[topic][lang] for topic in missing]
                refinements = [f"{terms[1]} {topic}"[:350] for topic in focus] + terms[1:]
                if modern:
                    subject = terms[0].split(" " + history_profile.DIRECTIONS["everyday"][lang], 1)[0]
                    refinements = [f"{subject} {topic}"[:350] for topic in focus] + terms[1:]
                choices = [terms[0], *refinements] if not calls else [*refinements, terms[0]]
                query = next((q for q in choices if (provider, q.casefold()) not in attempted and q not in calls), "")
                if fallback and not selected and (provider, terms[0].casefold()) not in attempted:
                    query = terms[0]
                if not query:
                    query = next((q for q in choices if (provider, q.casefold()) not in attempted), "")
                if not query:
                    providers.pop(0)
                    continue
                if query != terms[0] and not refinement:
                    refinement = "INSUFFICIENT_COVERAGE"
                    before = {source.source_id for source, _, _ in selected}
                attempted.add((provider, query.casefold()))
                calls.append(query)
                rows, error = fetch(provider, key, query, min(5, max(.1, 14 - (monotonic() - started))), control)
                counts[provider] = counts.get(provider, 0) + len(rows)
                if error:
                    issues[provider] = error
                    providers.pop(0)
                else:
                    with db:
                        for row in rows:
                            if not isinstance(row, dict):
                                continue
                            try:
                                doc = normalize_document(provider, query, row)
                            except (ValueError, TypeError, AttributeError):
                                continue
                            if doc is None:
                                continue
                            db.execute("INSERT OR IGNORE INTO research_documents VALUES (?,?,?,?,?)",
                                       (scope_key, provider, query.casefold(), doc.version, doc.model_dump_json()))
                            ingest(doc)
                    selected = select_documents(ranked, 5)[0]
                    if len(providers) > 1 and len(calls) >= 2 and not coverage_for(selected)[0]:
                        providers.pop(0)
                if providers and provider != providers[0]:
                    fallback = fallback or error or ("INSUFFICIENT_EVIDENCE" if rows else "SEARCH_NO_RESULTS")
            for source, fragment, entity in selected:
                doc = docs[str(source.url)]
                identifier = hashlib.sha256((scope_key + doc.version + fragment).encode()).hexdigest()[:20]
                fields = dict(evidence_id="ev-" + identifier, source_id=source.source_id, role=role,
                              fragment=fragment, year=scope.year, music_entity=entity,
                              music_recording_id=recording.recording_id if recording else None)
                evidence = ClassicalEvidence(**fields, work_id=scope.work_id) if isinstance(scope, ClassicalScope) else (
                    Evidence(**fields, country_key=scope.country_key))
                passages.append(Passage(source=source, evidence=evidence, document_version=doc.version,
                                        retrieved_at=doc.retrieved_at, provider=doc.provider, query=doc.query))
            if passages and not self.local_only:
                with db:
                    db.execute("INSERT OR REPLACE INTO research_evidence VALUES (?,?,?)",
                               (scope_key, version, json.dumps({
                                   "complete": coverage_for(selected)[0],
                                   "passages": [p.model_dump(mode="json") for p in passages],
                               })))
        urls = tuple(sorted(found or {str(p.source.url) for p in passages}))
        providers_used = tuple(dict.fromkeys([*counts, *(p.provider for p in passages)]))
        complete, coverage, missing = coverage_for([(p.source, p.evidence.fragment, p.evidence.music_entity)
                                                    for p in passages])
        shortfall = None if complete else "INSUFFICIENT_EVIDENCE" if passages else (
            "ALL_SOURCES_FILTERED" if found else "SOURCE_FETCH_FAILED" if issues else "SEARCH_NO_RESULTS")
        return SourceSearch(
            tuple(calls or dict.fromkeys(p.query for p in passages)), len(urls),
            [(p.source, p.evidence) for p in passages], not passages and bool(issues), urls, urls,
            issues=tuple(issues.items()), coverage=tuple(sorted(coverage)), provider_counts=tuple(counts.items()),
            missing_topics=tuple(missing), refinement_reason=refinement,
            refinement_added=sum(p.source.source_id not in before for p in passages) if refinement else 0,
            shortfall=shortfall, stop_reason="COVERED" if complete else (
                "LOCAL_ONLY" if self.local_only else "BUDGET_OR_PROVIDERS_EXHAUSTED"),
            providers=providers_used, external_calls=len(calls), fallback_reason=fallback,
            evidence_cache="hit" if evidence_hit else "miss",
            search_cache="skipped" if evidence_hit else "hit" if local else "miss",
            saved_evidence=len(passages) if not evidence_hit and not self.local_only else 0,
            search_ms=round((monotonic() - started) * 1000),
        )
