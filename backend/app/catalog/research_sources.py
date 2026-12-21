"""Role-scoped public documentary material. All URLs are built by the server."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from unicodedata import normalize
from urllib.parse import quote, urlencode, urlsplit

import requests
from pydantic import TypeAdapter

from backend.app.agents.contracts import ClassicalEvidence, ClassicalScope, EraRequest, Evidence, MusicEntity, ResearchScope, Role
from backend.app.agents.observability import RunControl
from backend.app.catalog.repository import CatalogRecording, CatalogRepository, CatalogSource


USER_AGENT = "Melodia/0.9 (https://github.com/alecloz/melodia)"
SONG_DOCUMENTS = json.loads(Path(__file__).with_name("song_documents.json").read_text(encoding="utf-8"))
PUBLISHERS = {"www.nashe.ru": "НАШЕ Радио"}
SCORES = {
    "moonlight": "Piano_Sonata_No._14_(Beethoven)", "eroica": "Symphony_No._3_(Beethoven)",
    "fifth": "Symphony_No._5_(Beethoven)", "nachtmusik": "Eine_kleine_Nachtmusik",
    "symphony40": "Symphony_No._40_(Mozart)", "magic-flute": "The_Magic_Flute",
    "swan-lake": "Swan_Lake", "overture1812": "1812_Overture", "nutcracker": "The_Nutcracker",
}
ROLE_CODES = dict(musicologist="M", historian="H", cultural_expert="C", economist="E", political_scientist="P")
ERA_PAGES = {
    ("US", 1982): {
        "historian": ("1982_in_the_United_States", "Equal_Rights_Amendment"),
        "cultural_expert": ("1982_in_American_television", "E.T._the_Extra-Terrestrial", "24th_Annual_Grammy_Awards"),
        "economist": ("Early_1980s_recession_in_the_United_States", "Tax_Equity_and_Fiscal_Responsibility_Act_of_1982"),
        "political_scientist": ("1982_United_States_elections", "Reagan_peace_plan"),
    },
    ("RU", 1988): {
        "historian": ("Буран_(космический_корабль)", "Спитакское_землетрясение", "Сумгаитский_погром"),
        "cultural_expert": ("Игла_(фильм)", "Асса_(фильм)", "Взгляд_(телепрограмма)"),
        "economist": ("Кооперативы_в_СССР", "Перестройка", "Экономика_СССР"),
        "political_scientist": ("XIX_конференция_КПСС", "Женевские_соглашения_(1988)", "Перестройка"),
    },
    ("ENGLAND", 1975): {
        "historian": ("1975_in_the_United_Kingdom", "Sex_Discrimination_Act_1975", "Equal_Pay_Act_1970"),
        "cultural_expert": ("Monty_Python_and_the_Holy_Grail", "Tommy_(1975_film)", "Sex_Pistols"),
        "economist": ("Social_Contract_(Britain)", "1973–1975_recession", "North_Sea_oil"),
        "political_scientist": ("1975_Conservative_Party_leadership_election", "1st_G6_summit"),
    },
}
RECORDING_PAGES = {
    "kino-1988": ("Группа_крови_(песня)", "Группа_крови_(альбом)", "Кино_(группа)"),
    "queen-1975": ("Bohemian_Rhapsody",),
    "jackson-1982": ("Billie_Jean", "Thriller_(album)"),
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
    "economist": ("экономика OR реформы OR цены", "economy OR wages OR trade", ("econom", "trade", "price", "wage", "currency", "recession", "unemploy", "debt", "financial", "banknote", "bankruptcy", "эконом", "торгов", "цен", "кооператив", "предприяти", "зарплат", "дефицит", "доход", "безработиц", "рубл")),
    "political_scientist": ("политика OR правительство OR выборы", "government OR politics OR reform", ("govern", "parliament", "politic", "treaty", "election", "senate", "coalition", "полит", "правитель", "выбор", "парламент")),
}
FOLLOW_UP = {
    "musicologist": ("запись OR выпуск OR жанр OR хит", "recording OR release OR genre OR charts"),
    "historian": ("общество OR наука OR достижения OR годы", "society OR science OR milestones OR timeline"),
    "cultural_expert": ("телевидение OR театр OR молодёжь OR рок", "television OR theatre OR youth OR popular culture"),
    "economist": ("зарплата OR занятость OR дефицит OR торговля", "employment OR prices OR wages OR industry"),
    "political_scientist": ("партия OR дипломатия OR договор OR переговоры", "elections OR diplomacy OR treaty OR foreign policy"),
}
MUSIC_HISTORY_SEARCH = {
    "ru": '"история создания" OR написание OR аранжировка OR интервью OR воспоминания OR запись',
    "en": 'songwriting OR composition OR "behind the song" OR arrangement OR interview OR recording',
}
MUSIC_HISTORY_TERMS = (
    "compos", "writ", "wrote", "record", "arrang", "premier", "first performed", "releas", "publish",
    "interview", "recall", "inspir", "studio", "lyric", "instrument", "chart", "soundtrack",
    "создан", "напис", "сочин", "аранжир", "запис", "студ", "премьер", "впервые", "исполн", "выпуск",
    "вспомин", "воспоминан", "интервью", "вдохнов", "парти", "инструмент", "саундтрек", "хит-парад",
)
MUSIC_LEAD = re.compile(r"\b(?:песня|композиция|сингл|song|single|track|альбом|album)\b")
ALBUM_TITLE = re.compile(r"\((?:альбом|album)\b", re.IGNORECASE)
REGIONS = {
    "СССР": r"ссср|советск\w*|союз\w* сср|рсфср",
    "Россия": r"росси\w*|российск\w*|рф",
    "England": r"england|english|britain|british|united kingdom|u\.?k\.?",
    "United States": r"united states|american\w*|(?-i:U\.?S\.?A?)",
}


def words(text: str) -> str:
    folded = normalize("NFC", text.casefold()).replace("ё", "е").replace("\u0301", "")
    return " ".join(re.findall(r"\w+", folded))


@dataclass(frozen=True)
class SourceSearch:
    queries: tuple[str, ...]
    found_documents: int
    materials: list[tuple[CatalogSource, Evidence]]
    unavailable: bool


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


class PublisherArticle(ArticleParagraphs):
    """Read the publisher's article body, excluding widgets and site chrome."""

    def __init__(self):
        super().__init__()
        self.body_depth = 0
        self.title = ""
        self.ignored = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and attrs.get("property") == "og:title":
            self.title = attrs.get("content") or ""
        if tag == "div" and (self.body_depth or attrs.get("itemprop") == "articleBody"):
            self.body_depth += 1
        if self.body_depth:
            if tag in {"script", "style"}:
                self.ignored = tag
            super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self.body_depth:
            if tag == self.ignored:
                self.ignored = None
            super().handle_endtag(tag)
            if tag == "div":
                self.body_depth -= 1

    def handle_data(self, data):
        if self.body_depth and not self.ignored:
            super().handle_data(data)


def select_fragment(
    paragraphs: list[str], year_words: re.Pattern, keywords: tuple[str, ...], *,
    work_page: bool = False, require_topic: bool = False, region: re.Pattern | None = None,
    limit: int | None = None,
) -> str:
    """Keep distinct, complete sentences with room for their dated context."""
    ranked = {}
    limit = limit or (3200 if work_page else 2000)
    topic_pattern = re.compile(r"\b(?:" + "|".join(re.escape(word) for word in keywords) + r")", re.IGNORECASE)
    for paragraph in paragraphs:
        if not work_page and not year_words.search(paragraph):
            continue
        if region and not region.search(paragraph):
            continue
        sentences = re.split(r"(?<=[.!?])(?<!\b[A-ZА-ЯЁ]\.)\s+(?=[A-ZА-ЯЁ«“\d])", paragraph)
        for index, sentence in enumerate(sentences):
            if len(sentence) < 35 or sentence.endswith(":") or len(sentence.encode("utf-8")) > limit:
                continue
            topical = len(set(match.casefold() for match in topic_pattern.findall(sentence)))
            dated = bool(year_words.search(sentence))
            if not topical and (not dated or require_topic) and not work_page:
                continue
            # Keep the adjacent dated sentence when a fact depends on the paragraph's chronology.
            excerpt = sentence
            if not dated and not work_page:
                anchor = next((line for line in sentences[max(0, index - 2):index] if year_words.search(line)), None)
                if not anchor:
                    continue
                excerpt = f"{anchor} {sentence}"
            score = 3 * dated + 2 * min(topical, 4)
            ranked.setdefault(words(excerpt), (score, len(ranked), excerpt))
    selected = []
    chosen_sentences = set()
    remaining = limit
    for _, position, excerpt in sorted(ranked.values(), key=lambda row: -row[0]):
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
                raise requests.RequestException(f"Public source HTTP {response.status_code}")
            data = bytearray()
            for block in response.iter_content(chunk_size=65536):
                data.extend(block)
                if len(data) > 4_000_000:
                    raise requests.RequestException("Wikimedia document exceeds size limit")
        body = data.decode("utf-8")
        self.repository.cache_document(url, body)
        return body

    def publisher_material(self, url: str, recording: CatalogRecording) -> tuple[CatalogSource, str] | None:
        target = urlsplit(url)
        publisher = PUBLISHERS.get(target.netloc)
        if target.scheme != "https" or not publisher or not re.fullmatch(r"/news/[a-z0-9-]+", target.path) or target.query or target.fragment:
            return None
        article = PublisherArticle()
        article.feed(self.document(url))
        lead = f" {words(' '.join(article.paragraphs[:4]))} "
        title = re.escape(words(recording.title))
        named_track = re.search(rf"\b(?:песн\w*|композиц\w*|song|track)\s+{title}\b", lead)
        if f" {words(recording.artist)} " not in lead or not named_track:
            return None
        fragment = select_fragment(
            article.paragraphs, re.compile(r"\b\d{4}\b"), MUSIC_HISTORY_TERMS, work_page=True, limit=2000,
        )
        if not fragment:
            return None
        return CatalogSource(source_id=url, title=article.title or f"{recording.title} · {publisher}", url=url), fragment

    def find(
        self, scope: ResearchScope, role: Role, control: RunControl, recording: CatalogRecording | None = None,
    ) -> SourceSearch:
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
        follow_up = FOLLOW_UP[role][language == "en"]
        second_region = "United Kingdom" if region == "England" else region
        secondary = f'"{second_region}" "{scope.year}" ({follow_up})'
        music_subject = None
        if classical and role == "musicologist":
            music_subject = scope.title.split(" (")[0], scope.composer.split()[-1]
            keywords += ("piano", "sonata", "movement", "dedicat", "adagio", "finale", "publication")
        elif isinstance(scope, EraRequest) and role == "musicologist":
            if recording is None:
                recording = next(iter(self.repository.find_recordings(scope)), None)
            if recording:
                music_subject = recording.title, recording.artist
        if role == "musicologist":
            keywords += MUSIC_HISTORY_TERMS
        unavailable = False
        queries = []
        found = set()
        visited = set()
        ranked = []
        habsburg = classical and scope.country in {"Habsburg monarchy", "Austrian Empire"}
        preferred = (
            HABSBURG_PAGES.get(role, ()) if habsburg else
            ERA_PAGES.get((scope.country_key, scope.year), {}).get(role, ()) if not classical else ()
        )
        if recording:
            preferred = RECORDING_PAGES.get(recording.recording_id, ())
        if classical:
            region_terms = r"Vienna|Habsburg\w*|Austria\w*|Holy Roman Empire" if habsburg else None
        else:
            region_terms = REGIONS[region]
        geography = re.compile(r"\b(?:" + region_terms + r")\b", re.IGNORECASE) if region_terms else None
        surrounding_years = re.compile(r"\b(?:" + "|".join(map(str, range(scope.year - 4, scope.year + 1))) + r")\b")
        topic = re.compile(r"\b(?:" + "|".join(map(re.escape, keywords)) + r")", re.IGNORECASE)
        canonical = SCORES[scope.work_id] if classical and role == "musicologist" else None
        if music_subject:
            title_query, artist_query = (value.replace('"', ' ').strip() for value in music_subject)
            languages = (language, "en" if language == "ru" else "ru")
            plans = [
                (lang, f'"{title_query}" "{artist_query}" ({MUSIC_HISTORY_SEARCH[lang]})')
                for lang in languages
            ]
        else:
            plans = [(language, item) for item in ((query,) if classical else (query, secondary))]

        if recording:
            for url in SONG_DOCUMENTS.get(recording.recording_id, ())[:2]:
                control.checkpoint()
                try:
                    material = self.publisher_material(url, recording)
                except (requests.RequestException, ValueError):
                    unavailable = True
                    continue
                if material:
                    source, fragment = material
                    found.add(str(source.url))
                    ranked.append((30, source, fragment, "composition"))

        for lang, search_query in plans:
            control.checkpoint()
            queries.append(search_query)
            root = f"https://{lang}.wikipedia.org"
            base = root + "/w/rest.php/v1"
            primary_pages = (canonical,) if canonical else preferred
            known_pages = primary_pages if lang == language else ()
            pages = []
            search_url = base + "/search/page?" + urlencode({"q": search_query, "limit": 4})
            try:
                pages = json.loads(self.document(search_url))["pages"]
                if not isinstance(pages, list):
                    raise ValueError("Invalid search result")
            except (requests.RequestException, ValueError, KeyError, TypeError):
                pages, unavailable = [], True
            hits = {
                page["key"]: page for page in pages[:4]
                if isinstance(page, dict) and isinstance(page.get("key"), str)
                and 0 < len(page["key"]) <= 300 and isinstance(page.get("title"), str) and page["title"]
            }
            found.update((lang, page.get("id") if type(page.get("id")) is int else key) for key, page in hits.items())
            for key in known_pages:
                hits.setdefault(key, {"key": key, "title": key.replace("_", " ")})
            pool = known_pages if canonical and known_pages else dict.fromkeys((*known_pages, *hits))
            remaining = max(0, 5 - len(visited)) if music_subject else 4
            for key in [key for key in pool if (lang, key) not in visited][:min(4, remaining)]:
                control.checkpoint()
                visited.add((lang, key))
                page = hits[key]
                title = page["title"]
                if re.search(r"disambiguation|значения\)", title, re.IGNORECASE):
                    continue
                if recording and key not in preferred and re.search(r"\b(?:film|фильм|covers?|versions)\b", title, re.IGNORECASE):
                    continue
                try:
                    article = ArticleParagraphs()
                    article.feed(self.document(base + "/page/" + quote(key, safe="") + "/html"))
                except (requests.RequestException, ValueError):
                    unavailable = True
                    continue
                entity: MusicEntity | None = None
                paragraphs = article.paragraphs
                if recording:
                    subject = f" {words(recording.title)} "
                    performer = f" {words(recording.artist)} "
                    lead = f" {words(' '.join(paragraphs[:3]))} "
                    article_title = words(title.split(" (")[0])
                    first = words(paragraphs[0]).partition(words(recording.title))[2] if paragraphs else ""
                    label = MUSIC_LEAD.search(first)
                    if ALBUM_TITLE.search(title) or (label and label[0] in {"альбом", "album"}):
                        entity = "album"
                    elif article_title == words(recording.title) and performer in lead and label:
                        entity = "composition"
                    elif article_title == words(recording.artist) and performer in lead:
                        entity = "artist"
                    else:
                        continue
                    if entity != "composition":
                        paragraphs = [line for line in paragraphs if subject in f" {words(line)} "]
                elif canonical:
                    if key != canonical or lang != language:
                        lead = f" {words(' '.join(paragraphs[:3]))} "
                        if words(title.split(" (")[0]) != words(title_query) or f" {words(artist_query)} " not in lead:
                            continue
                    entity = "classical_work"
                anchored = key in known_pages or bool(geography and geography.search(title))
                fragment = select_fragment(
                    paragraphs, surrounding_years if habsburg and anchored else year_words, keywords,
                    work_page=bool(entity),
                    require_topic=role == "economist" or (
                        key not in known_pages and role in {"cultural_expert", "political_scientist"}
                    ),
                    region=geography if not anchored and not entity else None,
                    limit=2000 if recording else None,
                )
                if not fragment:
                    continue
                page_id = page.get("id")
                url = root + (f"/?curid={page_id}" if type(page_id) is int else "/wiki/" + quote(key, safe=""))
                source_id = f"wikipedia-{lang}-{page_id if type(page_id) is int else key}"
                source = CatalogSource(source_id=source_id, title=f"{title} · Wikipedia (CC BY-SA)", url=url)
                breadth = len({match.casefold() for match in topic.findall(fragment)})
                score = 10 * (entity in {"composition", "classical_work"}) + 6 * (key in known_pages) + 3 * anchored + min(breadth, 6)
                ranked.append((score, source, fragment, entity))
            if not music_subject and len({words(fragment) for _, _, fragment, _ in ranked}) >= 3:
                break

        materials = []
        seen_sources = set()
        seen_lines = set()
        for _, source, fragment, entity in sorted(ranked, key=lambda row: -row[0]):
            lines = [line for line in fragment.splitlines() if words(line) not in seen_lines]
            if source.source_id in seen_sources or not lines:
                continue
            seen_sources.add(source.source_id)
            seen_lines.update(map(words, lines))
            fields = dict(evidence_id=f"W-{ROLE_CODES[role]}{len(materials) + 1}", source_id=source.source_id,
                          role=role, fragment="\n".join(lines), year=scope.year)
            if entity:
                fields.update(music_entity=entity, music_recording_id=recording.recording_id if recording else None)
            evidence = ClassicalEvidence(**fields, work_id=scope.work_id) if classical else Evidence(
                **fields, country_key=scope.country_key,
            )
            materials.append((source, evidence))
            if len(materials) == 3:
                break
        return SourceSearch(tuple(queries), len(found), materials, unavailable)


class ResearchLibrary:
    """Keep transient evidence and source identity stable for a single graph run."""

    def __init__(self, catalog: CatalogRepository, scope: ResearchScope, recording: CatalogRecording | None = None):
        self.catalog = catalog
        self.scope = scope
        self.recording = recording
        self.materials = {}
        self.sources = {}
        self.unavailable = []
        self.searches: dict[Role, SourceSearch] = {}

    def collect(self, provider: WikimediaSources, control: RunControl) -> None:
        roles = TypeAdapter(Role).json_schema()["enum"]
        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = {
                role: executor.submit(provider.find, self.scope, role, control, self.recording if role == "musicologist" else None)
                for role in roles
            }
            for role, job in jobs.items():
                search = job.result()
                self.searches[role] = search
                self.materials[role] = [evidence for _, evidence in search.materials]
                self.sources.update((source.source_id, source) for source, _ in search.materials)
                if search.unavailable:
                    self.unavailable.append(role)

    def find_evidence(self, request: ResearchScope, role: Role):
        if request != self.scope:
            return []
        curated = self.catalog.find_evidence(request, role) if isinstance(request, EraRequest) else []
        if self.recording and role == "musicologist":
            curated = [item for item in curated if item.evidence_id in self.recording.evidence_ids]
        external = self.materials.get(role, [])
        if role == "musicologist" and not (self.recording and self.recording.provenance):
            return [*external, *curated]
        return [*curated, *external]

    def find_recordings(self, request: ResearchScope):
        if request != self.scope or not isinstance(request, EraRequest):
            return []
        return [self.recording] if self.recording else self.catalog.find_recordings(request)

    def get_source(self, source_id: str):
        return self.sources.get(source_id) or self.catalog.get_source(source_id)
