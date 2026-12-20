"""Role-scoped public documentary material. All URLs are built by the server."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import quote, urlencode

import requests
from pydantic import TypeAdapter

from backend.app.agents.contracts import ClassicalEvidence, ClassicalScope, EraRequest, Evidence, ResearchScope, Role
from backend.app.agents.observability import RunControl
from backend.app.catalog.repository import CatalogRepository, CatalogSource


USER_AGENT = "Melodia/0.9 (https://github.com/alecloz/melodia)"
SCORES = {
    "moonlight": "Piano_Sonata_No._14_(Beethoven)", "eroica": "Symphony_No._3_(Beethoven)",
    "fifth": "Symphony_No._5_(Beethoven)", "nachtmusik": "Eine_kleine_Nachtmusik",
    "symphony40": "Symphony_No._40_(Mozart)", "magic-flute": "The_Magic_Flute",
    "swan-lake": "Swan_Lake", "overture1812": "1812_Overture", "nutcracker": "The_Nutcracker",
}
ROLE_CODES = dict(musicologist="M", historian="H", cultural_expert="C", economist="E", political_scientist="P")
US_1982_PAGES = {
    "historian": ("1982_in_the_United_States",),
    "cultural_expert": ("1982_in_American_television", "1982_in_American_music"),
    "economist": ("Early_1980s_recession_in_the_United_States", "Tax_Equity_and_Fiscal_Responsibility_Act_of_1982"),
    "political_scientist": ("1982_United_States_elections",),
}
HABSBURG_PAGES = {
    "historian": ("Treaty_of_Lunéville", "History_of_Vienna"),
    "cultural_expert": ("Theater_an_der_Wien", "Schikaneder"),
    "economist": ("Economy_of_the_Habsburg_monarchy", "Austro-Hungarian_Bank"),
    "political_scientist": ("Treaty_of_Lunéville", "War_of_the_Second_Coalition"),
}
TOPICS = {
    "musicologist": ("музыка OR альбом OR песня", "music OR album OR recording", ("music", "record", "compos", "album", "музык", "альбом", "песн")),
    "historian": ("история OR события", "history OR events", ("event", "history", "treaty", "истори", "событ", "состоял")),
    "cultural_expert": ("кино OR литература OR искусство", "cinema OR literature OR arts", ("film", "literat", "cultur", "art", "television", "theater", "theatre", "opera", "music", "кино", "фильм", "культур", "литератур")),
    "economist": ("экономика OR реформы OR цены", "economy OR wages OR trade", ("econom", "trade", "price", "wage", "currency", "recession", "unemploy", "debt", "financial", "banknote", "bankruptcy", "эконом", "торгов", "цен", "реформ")),
    "political_scientist": ("политика OR правительство OR выборы", "government OR politics OR reform", ("govern", "parliament", "politic", "treaty", "election", "senate", "coalition", "полит", "правитель", "выбор", "парламент")),
}


class ArticleParagraphs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paragraphs: list[str] = []
        self.parts: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "p":
            self.parts = []

    def handle_endtag(self, tag):
        if tag == "p" and self.parts is not None:
            text = re.sub(r"\[\d+\]", "", "".join(self.parts))
            self.paragraphs.append(" ".join(text.split()))
            self.parts = None

    def handle_data(self, data):
        if self.parts is not None:
            self.parts.append(data)


def select_fragment(
    paragraphs: list[str], year_words: re.Pattern, keywords: tuple[str, ...], *,
    work_page: bool = False, require_topic: bool = False, region: re.Pattern | None = None,
) -> str:
    """Keep distinct, complete sentences with room for their dated context."""
    ranked = {}
    limit = 3200 if work_page else 2000
    topic_pattern = re.compile(r"\b(?:" + "|".join(re.escape(word) for word in keywords) + r")", re.IGNORECASE)
    for paragraph in paragraphs:
        if not work_page and not year_words.search(paragraph):
            continue
        if region and not region.search(paragraph):
            continue
        sentences = re.split(r"(?<=[.!?])\s+(?=[A-ZА-ЯЁ«“\d])", paragraph)
        for index, sentence in enumerate(sentences):
            if len(sentence) < 35 or len(sentence.encode("utf-8")) > limit:
                continue
            topical = len(set(match.casefold() for match in topic_pattern.findall(sentence)))
            dated = bool(year_words.search(sentence))
            if not topical and (not dated or require_topic):
                continue
            # Keep the adjacent dated sentence when a fact depends on the paragraph's chronology.
            excerpt = sentence
            if not dated and not work_page:
                anchor = next((line for line in sentences[max(0, index - 2):index] if year_words.search(line)), None)
                if anchor:
                    excerpt = f"{anchor} {sentence}"
            score = 4 * dated + 2 * topical
            if excerpt not in ranked:
                ranked[excerpt] = (score, len(ranked))
    selected = []
    chosen_sentences = set()
    remaining = limit
    for excerpt, (_, position) in sorted(ranked.items(), key=lambda row: -row[1][0]):
        size = len(excerpt.encode("utf-8")) + bool(selected)
        if size > remaining or excerpt in chosen_sentences or any(excerpt in item for item in chosen_sentences):
            continue
        selected.append((position, excerpt))
        chosen_sentences.add(excerpt)
        remaining -= size
        if len(selected) == 7:
            break
    return "\n".join(text for _, text in sorted(selected))


class WikimediaSources:
    def __init__(self, repository: CatalogRepository):
        self.repository = repository

    def document(self, url: str) -> str:
        cached = self.repository.cached_document(url)
        if cached is not None:
            return cached
        with requests.get(
            url, headers={"User-Agent": USER_AGENT}, timeout=(3, 5), allow_redirects=False, stream=True,
        ) as response:
            if response.status_code != 200:
                raise requests.RequestException(f"Wikimedia HTTP {response.status_code}")
            data = bytearray()
            for block in response.iter_content(chunk_size=65536):
                data.extend(block)
                if len(data) > 4_000_000:
                    raise requests.RequestException("Wikimedia document exceeds size limit")
        body = data.decode("utf-8")
        self.repository.cache_document(url, body)
        return body

    def find(self, scope: ResearchScope, role: Role, control: RunControl, alternate: bool = False):
        russian, english, keywords = TOPICS[role]
        classical = isinstance(scope, ClassicalScope)
        if classical:
            region = scope.country
            language = "en"
        elif scope.country_key == "RU":
            region = "СССР" if scope.year < 1992 else "Россия"
            language = "ru"
        else:
            region = "United States" if scope.country_key == "US" else "England"
            language = "en"
        years = range((scope.start_year or scope.year) if classical else scope.year, scope.year + 1)
        year_words = re.compile(r"\b(?:" + "|".join(map(str, years)) + r")\b")
        focus = russian if language == "ru" else english
        query = f'"{region}" "{scope.year}" ({focus})'
        if classical and role == "musicologist":
            query = f'"{scope.title.split(" (")[0]}" "{scope.composer.split()[-1]}"'
            keywords += ("piano", "sonata", "movement", "dedicat", "adagio", "finale", "publication")
        if alternate:
            adjective = "советский" if scope.year < 1992 else "российский"
            query = f'"{scope.year}" {adjective} фильм'
        root = f"https://{language}.wikipedia.org"
        base = root + "/w/rest.php/v1"
        search = base + "/search/page?" + urlencode({"q": query, "limit": 4})
        unavailable = False
        try:
            pages = json.loads(self.document(search))["pages"]
            if not isinstance(pages, list):
                return [], True
        except (requests.RequestException, ValueError, KeyError, TypeError):
            pages, unavailable = [], True
        if classical and role == "musicologist":
            canonical = SCORES[scope.work_id]
            pages = [next(
                (page for page in pages if isinstance(page, dict) and page.get("key") == canonical),
                {"key": canonical, "title": canonical.replace("_", " ")},
            )]
        elif role == "musicologist" and isinstance(scope, EraRequest):
            recordings = self.repository.find_recordings(scope)
            if recordings:
                recording = recordings[0]
                tokens = re.sub(r'["\\]', ' ', f"{recording.artist} {recording.title}")
                precise = base + "/search/page?" + urlencode({"q": tokens, "limit": 2})
                try:
                    matches = json.loads(self.document(precise))["pages"]
                    if isinstance(matches, list):
                        pages = [*matches[:2], *pages]
                except (requests.RequestException, ValueError, KeyError, TypeError):
                    unavailable = True

        materials = []
        habsburg = classical and scope.country in {"Habsburg monarchy", "Austrian Empire"}
        preferred = (
            HABSBURG_PAGES.get(role, ()) if habsburg else
            US_1982_PAGES.get(role, ()) if isinstance(scope, EraRequest) and scope.country_key == "US" and scope.year == 1982 else ()
        )
        if preferred:
            pages = [{"key": key, "title": key.replace("_", " ")} for key in preferred] + pages
        regional_terms = re.compile(r"\b(?:Vienna|Habsburg\w*|Austria\w*|Holy Roman Empire)\b", re.IGNORECASE)
        surrounding_years = re.compile(r"\b(?:" + "|".join(map(str, range(scope.year - 4, scope.year + 1))) + r")\b")
        seen_pages = set()
        for page in pages[:4]:
            control.checkpoint()
            if not isinstance(page, dict):
                continue
            title, key = page.get("title"), page.get("key")
            if not isinstance(title, str) or not title or not isinstance(key, str) or not key or len(key) > 300:
                continue
            if key in seen_pages:
                continue
            seen_pages.add(key)
            # Disambiguation pages and unrelated music hits are never sent as evidence.
            if classical and role == "musicologist":
                if key != SCORES[scope.work_id]:
                    continue
            try:
                article = ArticleParagraphs()
                article.feed(self.document(base + "/page/" + quote(key, safe="") + "/html"))
            except (requests.RequestException, ValueError):
                unavailable = True
                continue
            anchored = key in preferred
            fragment = select_fragment(
                article.paragraphs, surrounding_years if habsburg and anchored else year_words, keywords,
                work_page=classical and role == "musicologist",
                require_topic=role in {"cultural_expert", "economist", "political_scientist"},
                region=regional_terms if habsburg and role != "musicologist" and not anchored else None,
            )
            if not fragment:
                continue
            page_id = page.get("id")
            url = root + (f"/?curid={page_id}" if type(page_id) is int else "/wiki/" + quote(key, safe=""))
            source_id = f"wikipedia-{language}-{page_id if type(page_id) is int else key}"
            source = CatalogSource(source_id=source_id, title=f"{title} · Wikipedia (CC BY-SA)", url=url)
            code = ROLE_CODES[role]
            fields = dict(evidence_id=f"W-{code}{len(materials) + 1}", source_id=source_id, role=role, fragment=fragment, year=scope.year)
            evidence = ClassicalEvidence(**fields, work_id=scope.work_id) if classical else Evidence(
                **fields, country_key=scope.country_key,
            )
            materials.append((source, evidence))
            if len(materials) == 3:
                break
        if not materials and not unavailable and role == "cultural_expert" and language == "ru" and not alternate:
            return self.find(scope, role, control, alternate=True)
        return materials, unavailable


class ResearchLibrary:
    """Keep transient evidence and source identity stable for a single graph run."""

    def __init__(self, catalog: CatalogRepository, scope: ResearchScope):
        self.catalog = catalog
        self.scope = scope
        self.materials = {}
        self.sources = {}
        self.unavailable = []

    def collect(self, provider: WikimediaSources, control: RunControl) -> None:
        roles = TypeAdapter(Role).json_schema()["enum"]
        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = {role: executor.submit(provider.find, self.scope, role, control) for role in roles}
            for role, job in jobs.items():
                materials, unavailable = job.result()
                self.materials[role] = [evidence for _, evidence in materials]
                self.sources.update((source.source_id, source) for source, _ in materials)
                if unavailable:
                    self.unavailable.append(role)

    def find_evidence(self, request: ResearchScope, role: Role):
        if request != self.scope:
            return []
        curated = self.catalog.find_evidence(request, role) if isinstance(request, EraRequest) else []
        return [*curated, *self.materials.get(role, [])]

    def find_recordings(self, request: ResearchScope):
        return self.catalog.find_recordings(request) if request == self.scope and isinstance(request, EraRequest) else []

    def get_source(self, source_id: str):
        return self.sources.get(source_id) or self.catalog.get_source(source_id)
