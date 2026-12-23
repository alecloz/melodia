"""Role-scoped public documentary material. All URLs are built by the server."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from time import monotonic
from unicodedata import normalize
from urllib.parse import parse_qs, quote, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import requests
from pydantic import TypeAdapter

from backend.app.agents.contracts import ClassicalEvidence, ClassicalScope, EraRequest, Evidence, MusicEntity, ResearchScope, Role
from backend.app.agents.evidence_quality import incomplete_line
from backend.app.agents.observability import RunControl
from backend.app.catalog.repository import CatalogRecording, CatalogRepository, CatalogSource


USER_AGENT = "Melodia/0.9 (https://github.com/alecloz/melodia)"
SEARCH_DEADLINE = ContextVar("search_deadline", default=float("inf"))
WEB_PUBLISHERS = {
    "musicologist": ("nashe.ru", "gr-oborona.ru", "rollingstone.com", "billboard.com",
                     "officialcharts.com", "nme.com", "soundonsound.com", "pitchfork.com",
                     "songfacts.com", "songwriteruniverse.com", "theguardian.com", "americansongwriter.com",
                     "afisha.ru", "kommersant.ru", "daily.afisha.ru", "intermedia.ru", "musicradar.com", "udiscovermusic.com",
                     "theartsdesk.com", "grammy.com", "allmusic.com", "mixonline.com", "recordingmag.com"),
    "historian": ("archives.gov", "nationalarchives.gov.uk", "prlib.ru", "britannica.com",
                  "history.com", "loc.gov", "iwm.org.uk", "theguardian.com", "history.state.gov", "bbc.co.uk", "bbc.com", "tass.ru"),
    "cultural_expert": ("culture.ru", "mosfilm.ru", "bfi.org.uk", "bbc.co.uk", "bbc.com",
                        "criterion.com", "bafta.org", "oscars.org", "vanda.ac.uk", "tate.org.uk", "culture.gov.ru",
                        "collections.vam.ac.uk", "vam.ac.uk", "screenonline.org.uk", "britishmuseum.org", "theguardian.com", "kommersant.ru"),
    "economist": ("rosstat.gov.ru", "cbr.ru", "worldbank.org", "imf.org", "ons.gov.uk",
                  "bankofengland.co.uk", "fred.stlouisfed.org", "census.gov", "bls.gov", "bea.gov", "federalreservehistory.org", "oecd.org"),
    "political_scientist": ("un.org", "archives.gov", "parliament.uk", "gov.uk", "state.gov",
                            "bbc.com", "hansard.parliament.uk", "legislation.gov.uk", "congress.gov", "britannica.com", "tass.ru", "kommersant.ru"),
}
SONG_DOCUMENTS = json.loads(Path(__file__).with_name("song_documents.json").read_text(encoding="utf-8"))
PUBLISHERS = {
    "www.nashe.ru": ("НАШЕ Радио", r"/news/[a-z0-9-]+"),
    "gr-oborona.ru": ("Официальный сайт Гражданской обороны", r"/pub/offline/\d+\.html"),
}
SCORES = {
    "moonlight": "Piano_Sonata_No._14_(Beethoven)", "eroica": "Symphony_No._3_(Beethoven)",
    "fifth": "Symphony_No._5_(Beethoven)", "nachtmusik": "Eine_kleine_Nachtmusik",
    "symphony40": "Symphony_No._40_(Mozart)", "magic-flute": "The_Magic_Flute",
    "swan-lake": "Swan_Lake", "overture1812": "1812_Overture", "nutcracker": "The_Nutcracker",
}
ROLE_CODES = dict(musicologist="M", historian="H", cultural_expert="C", economist="E", political_scientist="P")
ERA_PAGES = {
    ("RU", 1989): {
        "historian": ("Перепись_населения_СССР_(1989)", "Вывод_советских_войск_из_Афганистана"),
        "cultural_expert": ("Московский_международный_кинофестиваль_1989", "Московский_международный_фестиваль_мира"),
        "economist": ("Экономический_кризис_в_СССР_(1989—1991)", "Забастовки_шахтёров_СССР_в_1989_году"),
        "political_scientist": ("Выборы_народных_депутатов_СССР_(1989)", "I_Съезд_народных_депутатов_СССР", "Мальтийский_саммит"),
    },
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
    "musicologist": ("музыка альбом песня", "music album recording", ("music", "record", "compos", "album", "музык", "альбом", "песн")),
    "historian": ("общество главные события", "major national events", ("event", "history", "treaty", "истори", "событ", "состоял", "реформ", "обществен", "населени", "national", "crisis", "social", "protest")),
    "cultural_expert": ("популярные фильмы культура", "popular films culture", ("film", "literat", "cultur", "art", "television", "theater", "theatre", "opera", "music", "кино", "фильм", "культур", "литератур", "телевид", "фестивал", "festival", "молодеж")),
    "economist": ("экономика цены", "economy wages", ("econom", "trade", "price", "wage", "currency", "recession", "unemploy", "debt", "financial", "banknote", "bankruptcy", "эконом", "торгов", "цен", "кооператив", "предприяти", "зарплат", "дефицит", "доход", "безработиц", "рубл", "инфляц", "inflation", "earnings", "income", "employment")),
    "political_scientist": ("политика правительство", "government policy", ("govern", "parliament", "politic", "treaty", "election", "senate", "coalition", "полит", "правитель", "выбор", "парламент", "закон", "соглашен", "дипломат", "agreement", "president", "legislation")),
}
FOLLOW_UP = {
    "musicologist": ("запись выпуск жанр хит", "recording release genre charts"),
    "historian": ("наука достижения", "social change timeline"),
    "cultural_expert": ("телевидение молодёжь", "television youth culture"),
    "economist": ("зарплата дефицит", "employment prices"),
    "political_scientist": ("дипломатия договор", "elections diplomacy"),
}
MUSIC_HISTORY_SEARCH = {
    "ru": "история создания аранжировка",
    "en": "writing recording",
}
MUSIC_HISTORY_TERMS = (
    "compos", "writ", "wrote", "record", "arrang", "premier", "first performed", "releas", "publish",
    "interview", "recall", "inspir", "studio", "lyric", "instrument", "chart", "soundtrack",
    "создан", "напис", "сочин", "аранжир", "запис", "студ", "премьер", "впервые", "исполн", "выпуск",
    "вспомин", "воспоминан", "интервью", "вдохнов", "парти", "инструмент", "саундтрек", "хит-парад", "куплет",
    "замыс", "придум", "мелоди", "звуч", "гитар", "вокал", "критик", "сингл", "популяр", "идея",
    "guitar", "vocal", "melody", "critic", "hit", "sound", "idea", "chorus", "verse", "single", "produced",
)
TRACK_NAME = r"(?:песн\w*|композиц\w*|трек\w*|сингл\w*|song|track|single)"
ALBUM_NAME = r"(?:альбом\w*|album|mini album|ep)"
MUSIC_DETAIL = re.compile(r"\b(?:" + "|".join(map(re.escape, MUSIC_HISTORY_TERMS)) + r")", re.IGNORECASE)
REGIONS = {
    "СССР": r"ссср|советск\w*|союз\w* сср|рсфср",
    "Россия": r"росси\w*|российск\w*|рф",
    "England": r"england|english|britain|british|united kingdom|u\.?k\.?",
    "United States": r"united states|american\w*|(?-i:U\.?S\.?A?)",
}
INSTITUTIONAL_PAGES = {
    ("US", 1982, "economist"): (
        ("Federal Reserve History", "https://www.federalreservehistory.org/essays/recession-of-1981-82"),
    ),
    ("RU", 1991, "cultural_expert"): (
        ("Мосфильм", "https://mosfilm.ru/about/news/1980-90-e-gg-perestroyka-i-gody-krizisa-/"),
    ),
    ("ENGLAND", 1981, "cultural_expert"): (
        ("British Film Institute", "https://www.bfi.org.uk/features/four-documentaries-activism-britain-1970s-80s"),
    ),
    ("RU", 1991, "economist"): (
        ("История Банка России", "https://www.cbr.ru/about_br/history/"),
        ("Указ РСФСР о внешнеэкономической деятельности", "https://base.garant.ru/5217140/"),
    ),
    ("RU", 1991, "political_scientist"): (
        ("Президентская библиотека · Беловежское соглашение", "https://www.prlib.ru/history/619792"),
    ),
}


INTENTS = {
    "authorship": re.compile(r"\b(?:songwrit|writers?\b|composer|written (?:and produced )?by|wrote|автор|композитор|написал)", re.I),
    "production": re.compile(r"\b(?:producer|produced by|production|продюс)", re.I),
    "recording": re.compile(r"\b(?:recorded|studio|recording session|записан|записал|студи)", re.I),
    "reviews": re.compile(r"\b(?:review|critics?|реценз|критик)", re.I),
    "creation": re.compile(
        r"\b(?:замыс\w*|сочин\w*|напис\w*|придум\w*|вдохнов\w*|записал\w*|записыв\w*|записан\w*|"
        r"создавал\w*|родил\w*|аранжиров\w* менял\w*|wrote|written|writing|inspired|recorded|"
        r"recording sessions?|came up with|composed|songwriting)\b", re.I),
    "sound": re.compile(r"\b(?:звуч|аранжир|гитар|вокал|ритм|жанр|синтезатор|мелоди|сходств|структур|sound|guitar|vocal|genre|synth|arrang|rhythm|musical|melod|chord|similar|structure|progression)", re.I),
    "impact": re.compile(r"\b(?:чарт|хит|популяр|влиян|критик|ротаци|мест[аое]|позици|chart|peaked|reached number|hit\b|popular|influenc|critic|airplay)", re.I),
    "identity": re.compile(r"\b(?:релиз|альбом|вышл|исполн|автор|album|release|single|performed|singer)", re.I),
}
MAJOR_EVENT = re.compile(
    r"\b(?:национальн|массов|миллион|впервые|реформ|кризис|всенарод|дефицит|населени|семь[ия]|"
    r"national|major|million|first\b|crisis|reform|households|nationwide|record high|box office)", re.I)
BIOGRAPHY = re.compile(r"\b(?:родил[ас]|скончал|умер\b|некролог|born\b|died\b|obituary)", re.I)
SPECIALIST = re.compile(
    r"\b(?:tournament|championship|league|competition|match|fixture|quarterfinal|"
    r"чемпионат|соревнован|матч|турнир|NAIRU|non-accelerating inflation)", re.I)
PERIOD_AVERAGE = re.compile(
    r"(?=.*\b(?:average|mean|averaged|средн\w*))(?=.*\b(?:19|20)\d{2}\s*(?:[-–—]|to|по)\s*\d{2,4}\b)", re.I)
PUBLIC_IMPACT = re.compile(
    r"\b(?:across the country|nationwide|households|viewers|audiences|workers|consumers|cost of living|"
    r"покупател|миллион|зрител|домохозяйств|всей стран|уровень жизни|населени)", re.I)


def significance(text: str) -> int:
    score = min(6, 2 * len(set(MAJOR_EVENT.findall(text.casefold()))))
    if PUBLIC_IMPACT.search(text):
        score += 5
    elif SPECIALIST.search(text) or BIOGRAPHY.search(text):
        score -= 10
    if PERIOD_AVERAGE.search(text):
        score -= 12
    return score


def publisher_id(url) -> str:
    host = urlsplit(str(url)).hostname or ""
    if host.endswith(".wikipedia.org"):
        return "wikipedia.org"
    host = host.removeprefix("www.")
    return {"bbc.co.uk": "bbc.com", "openalex.org": "doi.org"}.get(host, host)


def music_intents(fragment: str) -> set[str]:
    fragment = re.sub(r"\[Вопрос .*?\] Ответ: ", "", fragment)
    covered = {name for name, pattern in INTENTS.items() if pattern.search(fragment)}
    if "creation" in covered and not any(
        INTENTS["creation"].search(line) and not re.search(
            r"^(?:\[.*?\]\s*)?(?:songwriters?|writers?|автор\w*)\s*[:—]|"
            r"\b(?:was |is )?written (?:and produced )?by [^.,]+[.]?$", line, re.I,
        ) for line in fragment.splitlines()
    ):
        covered.discard("creation")
    return covered


def select_documents(ranked, limit):
    """Reward new coverage only after evidence passes subject and period checks."""
    selected = []
    publishers = set()
    seen = set()
    covered = set()
    pending = list(ranked)
    # Give a small bonus to independently worded accounts sharing specific event terms.
    event_terms = {
        source.source_id: set(re.findall(r"\b[\w-]{6,}\b", fragment.casefold()))
        for _, source, fragment, entity in ranked if entity is None
    }
    corroborated = set()
    for _, source, _, entity in ranked:
        if entity is not None:
            continue
        terms = event_terms[source.source_id]
        for _, other, _, kind in ranked:
            if kind is not None or publisher_id(source.url) == publisher_id(other.url):
                continue
            other_terms = event_terms[other.source_id]
            overlap = len(terms & other_terms)
            if 4 <= overlap < .8 * min(len(terms), len(other_terms)):
                corroborated.add(source.source_id)
                break
    while pending and len(selected) < limit:
        def priority(row):
            score, source, fragment, entity = row
            if entity == "composition":
                fresh = music_intents(fragment) - covered
                score += 12 * ("creation" in fresh) + 3 * len(fresh)
            elif entity is None:
                score += significance(fragment) + 3 * (source.source_id in corroborated)
            return score + 10 * (publisher_id(source.url) not in publishers)

        row = max(pending, key=priority)
        pending.remove(row)
        _, source, fragment, entity = row
        if any(source.source_id == item[0].source_id for item in selected):
            continue
        lines = []
        for line in fragment.splitlines():
            key = words(line)
            if not key or key in seen:
                continue
            # A syndicated passage with an extra introduction is still one account.
            if len(key) >= 120 and any(
                min(len(key), len(previous)) >= .9 * max(len(key), len(previous))
                and (key in previous or previous in key) and re.findall(r"\d+", key) == re.findall(r"\d+", previous)
                for previous in seen
            ):
                continue
            lines.append(line)
            seen.add(key)
        if not lines:
            continue
        fragment = "\n".join(lines)
        selected.append((source, fragment, entity))
        publishers.add(publisher_id(source.url))
        if entity == "composition":
            covered.update(music_intents(fragment))
    return selected, covered, publishers


def refinement_reason(documents, intents, publishers, recording):
    if not documents:
        return "INSUFFICIENT_EVIDENCE"
    if recording and "creation" not in intents:
        return "SONG_CREATION_INCOMPLETE"
    if len(publishers) < 2:
        return "INSUFFICIENT_SOURCE_DIVERSITY"
    if (recording and not {"impact", "sound"} <= intents) or len(documents) < 3:
        return "INSUFFICIENT_EVIDENCE"
    return None


def latin_name(name: str) -> str:
    return name.translate(str.maketrans(dict(zip(
        "абвгдежзийклмнопрстуфхцчшщъыьэюя",
        ("a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p",
         "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya"),
    ))))

def artist_matches(text: str, artist: str) -> bool:
    folded = f" {words(text)} "
    name = words(artist)
    return any(alias and f" {alias} " in folded for alias in (name, latin_name(name)))


def words(text: str) -> str:
    folded = normalize("NFKC", text.casefold()).replace("ё", "е").replace("\u0301", "")
    return " ".join(re.findall(r"\w+", folded))


def names_song(text: str, title: str) -> bool:
    subject = re.escape(words(title))
    return bool(re.search(
        rf"\b(?:{TRACK_NAME}\s+{subject}|{subject}\s+(?:(?:is|was) (?:an?|the) (?:[a-z-]+ )?|это )?{TRACK_NAME})\b",
        words(text),
    ))


def balanced_song_lines(excerpts: list[str], market: re.Pattern | None) -> str:
    candidates = list(dict.fromkeys(excerpts))
    selected = []
    covered = set()
    remaining = 2000
    weights = {"creation": 9, "authorship": 8, "production": 8, "recording": 7, "sound": 7, "reviews": 5,
               "market": 6, "impact": 3, "identity": 2}
    topics = {}
    chart_lines = 0
    for line in candidates:
        topics[line] = music_intents(line)
        if market and market.search(line) and "impact" in topics[line]:
            topics[line].add("market")
    while candidates:
        line = max(candidates, key=lambda value: sum(weights[t] for t in topics[value] - covered))
        candidates.remove(line)
        chart_only = "impact" in topics[line] and topics[line] <= {"impact", "market", "identity"}
        if chart_only and chart_lines >= 3 and "market" not in topics[line]:
            continue
        size = len(line.encode()) + bool(selected)
        if size <= remaining and not any(line in chosen for chosen in selected):
            selected.append(line)
            chart_lines += int(chart_only)
            remaining -= size
            covered.update(topics[line])
    return "\n".join(selected)


def song_excerpt(
    paragraphs: list[str], title: str, *, direct: bool, year: int | None = None, interview: bool = False,
    dedicated: bool = False, market: re.Pattern | None = None,
) -> str:
    excerpts = []
    section = ""
    for position, paragraph in enumerate(paragraphs):
        if paragraph.startswith("[section] "):
            section = words(paragraph[10:])
            continue
        following_paragraph = paragraphs[position + 1] if position + 1 < len(paragraphs) else ""
        named = names_song(paragraph, title)
        if interview and paragraph.endswith("?") and (named or (
            dedicated and f" {words(title)} " in f" {words(paragraph)} " and not re.search(ALBUM_NAME, paragraph, re.I)
        )):
            if (following_paragraph and not following_paragraph.endswith("?")
                    and not re.search(rf"\b{TRACK_NAME}\s+[«“\"]", following_paragraph, re.I)
                    and not re.search(r"\b(?:другую песню|другой альбом|another song|different track)\b",
                                      following_paragraph, re.I)
                    and (MUSIC_DETAIL.search(following_paragraph) or INTENTS["creation"].search(following_paragraph))):
                question = re.split(r"(?<=[.!])\s+", paragraph)[-1]
                if not re.match(r"^(?:[—–-]\s*)?(?:как|где|когда|почему|how|where|when)\b", question, re.I):
                    question = f"О песне «{title}»"
                excerpts.append(f"[Вопрос о песне «{title}», не свидетельство: {question}] Ответ: {following_paragraph}")
            continue
        sentences = re.split(r"(?<=[.!?])(?<!\b[A-ZА-ЯЁ]\.)\s+(?=[A-ZА-ЯЁ«“\d])", paragraph)
        previous_subject = False
        for index, sentence in enumerate(sentences):
            explicit = names_song(sentence, title)
            about_target = f" {words(title)} " in f" {words(sentence)} "
            section_topic = re.match(
                r"(?:background|composition|writing|recording|production|credits|история создания|запись|создание)\b",
                section,
            )
            related = dedicated and (previous_subject or section_topic or position < 2) and (
                re.match(r"^(?:it|its|this (?:song|single|track)|the (?:song|single|track|lyrics)|"
                         r"она|её|эта песня|мелодия|текст песни)\b", sentence, re.I)
                or (section_topic and not re.search(r'[«“"]', sentence))
            ) and not re.search(r"\b(?:another|other|different|друг\w*)\s+(?:song|track|песн\w*)", sentence, re.I)
            previous_subject = explicit or bool(related)
            if dedicated and not explicit and (about_target or related) and music_intents(sentence) and not re.search(
                rf"\b{ALBUM_NAME}\s+[«“\"]", sentence, re.I
            ) and not sentence.endswith("?"):
                excerpts.append(sentence if about_target else f"[О песне «{title}».] {sentence}")
                continue
            continuation = dedicated and re.match(
                r"(?:сама песня|песня (?:стала|была|родилась)|замысел песни|текст песни|"
                r"the song (?:was|became|began)|the track was|the lyrics were)\b", words(sentence),
            ) and not re.search(r"[«“\"]", sentence)
            if dedicated and f" {words(title)} " in f" {words(sentence)} " and not re.search(
                rf"\b(?:{ALBUM_NAME}|{TRACK_NAME})\b", sentence, re.I
            ) and MUSIC_DETAIL.search(sentence):
                explicit = True
            if not (explicit or continuation) or sentence.endswith("?"):
                continue
            argument = sentence if explicit else f"[О песне «{title}».] {sentence}"
            if dedicated and index:
                speaker = re.match(
                    r"(?:Музыкальный критик|Критик|Music critic)\s+([A-ZА-ЯЁ][\w-]+\s+([A-ZА-ЯЁ][\w-]+))",
                    sentences[index - 1],
                )
                if speaker and speaker[2] in sentence and speaker[1] not in sentence:
                    argument = f"[Критик: {speaker[1]}.] {argument}"
            if direct and not dedicated and index + 1 < len(sentences):
                following = sentences[index + 1]
                continuation = re.match(
                    r"(?:она|ее|этот трек|эта песня|ее текст|слова для нее|при подготовке аранжировки|it|its|this song|the song|the track|the lyrics)\b",
                    words(following),
                )
                if continuation and MUSIC_DETAIL.search(following) and not re.search(r"[«“\"]", following):
                    argument += " " + following
            if year is not None and not re.search(rf"\b{year}\b", argument) and "creation" not in music_intents(argument):
                continue
            if not direct and not MUSIC_DETAIL.search(argument):
                continue
            excerpts.append(argument)
    if direct and excerpts:
        for current, following in zip(paragraphs, paragraphs[1:]):
            if (names_song(current, title) and MUSIC_DETAIL.search(following)
                    and not current.endswith("?") and re.match(r"при подготовке аранжировки\b", words(following))
                    and not re.search(r"[«“\"]", following)):
                excerpts.append(f"{current} {following}")
    return balanced_song_lines(excerpts, market)


def song_page(title: str, paragraphs: list[str], recording: CatalogRecording) -> tuple[MusicEntity, str] | None:
    if not paragraphs:
        return None
    title_key = words(title.split(" (")[0])
    subject = words(recording.title)
    lead = f" {words(' '.join(paragraphs[:3]))} "
    if not artist_matches(lead, recording.artist):
        return None
    first = words(paragraphs[0]).partition(subject)[2] if title_key == subject else ""
    album = bool(re.search(rf"\({ALBUM_NAME}\b", title, re.IGNORECASE) or re.match(
        rf"\s*(?:(?:is|was) (?:the |an? )?)?(?:(?:студийный|музыкальный|studio|compilation|\d+(?:st|nd|rd|th)?)\s+)*{ALBUM_NAME}\b",
        first,
    ))
    if title_key == subject and not album and any(names_song(line, recording.title) for line in paragraphs[:3]):
        region = {"ENGLAND": "England", "US": "United States", "RU": "СССР" if recording.release_year < 1992 else "Россия"}
        market = re.compile(r"\b(?:" + REGIONS[region[recording.country_key]] + r")\b", re.I)
        return "composition", song_excerpt(paragraphs, recording.title, direct=True, dedicated=True, market=market)
    if album or title_key == words(recording.artist):
        return ("album" if album else "artist"), song_excerpt(
            paragraphs, recording.title, direct=False,
            year=recording.first_release_year if recording.popularity_year else recording.release_year,
        )
    return None


ERA_TOPICS = {
    "historian": {
        "society": r"societ|public|national|protest|обществен|населен|протест|массов",
        "change": r"reform|crisis|change|disaster|реформ|кризис|измен|катастроф",
        "science": r"science|technology|discovery|наук|открыт|технолог",
    },
    "cultural_expert": {
        "screen": r"cinema|film|television|tv\b|broadcast|box office|кино|фильм|телевид|телепередач",
        "arts": r"theatr|theater|novel|book|literat|exhibition|festival|театр|литератур|выстав|фестивал",
        "leisure": r"fashion|youth|audience|popular culture|мод[аеы]|молод[её]ж|досуг|зрител",
    },
    "economist": {
        "living_cost": r"price|inflation|cost of living|housing|цен|инфляц|жиль|дефицит",
        "employment": r"employ|unemploy|jobs|wage|income|зарплат|занятост|безработ|доход",
        "growth": r"growth|recession|gdp|economic policy|рост|спад|ввп|экономическ",
    },
    "political_scientist": {
        "government": r"government|election|parliament|president|правитель|выбор|президент|парламент",
        "law": r"reform|legislat|law|act\b|закон|реформ|указ",
        "diplomacy": r"treaty|agreement|diploma|договор|соглашен|дипломат",
    },
}


def provider_error(error: Exception) -> str:
    if isinstance(error, requests.Timeout):
        return "SOURCE_TIMEOUT"
    if isinstance(error, requests.RequestException):
        if error.response is not None:
            return f"HTTP_{error.response.status_code}"
        return "SOURCE_FETCH_FAILED"
    return "SOURCE_EXTRACTION_FAILED"


def publisher_links(hrefs, role):
    """Use only canonical public HTTPS paths on the role's trusted hosts."""
    urls = {}
    for href in hrefs:
        try:
            target = urlsplit(href)
        except ValueError:
            continue
        host = (target.hostname or "").removeprefix("www.")
        if target.scheme != "https" or target.netloc not in {host, f"www.{host}"} or not target.path.strip("/"):
            continue
        if host in WEB_PUBLISHERS[role] and len(target.path) < 1500 and "\\" not in target.path:
            urls.setdefault(host, urlunsplit(("https", target.netloc, target.path, "", "")))
    return tuple(urls.values())


@dataclass(frozen=True)
class SourceSearch:
    queries: tuple[str, ...]
    found_documents: int
    materials: list[tuple[CatalogSource, Evidence]]
    unavailable: bool
    discovered_urls: tuple[str, ...] = ()
    received_urls: tuple[str, ...] = ()
    issues: tuple[tuple[str, str], ...] = ()
    coverage: tuple[str, ...] = ()
    refinement_reason: str | None = None
    refinement_added: int = 0
    shortfall: str | None = None
    provider_counts: tuple[tuple[str, int], ...] = ()
    missing_topics: tuple[str, ...] = ()
    stop_reason: str | None = None
    providers: tuple[str, ...] = ()
    external_calls: int = 0
    fallback_reason: str | None = None
    evidence_cache: str = "skipped"
    search_cache: str = "skipped"
    saved_evidence: int = 0
    search_ms: int = 0



class ArticleParagraphs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paragraphs: list[str] = []
        self.parts: list[str] | None = None
        self.title = ""
        self.in_title = False
        self.skip = []
        self.links = []
        self.cells = []
        self.credits = []
        self.chart_heading = ""

    def handle_starttag(self, tag, attrs):
        if tag in {"nav", "footer", "aside", "script", "style", "sup", "form", "noscript"}:
            self.skip.append(tag)
        if self.skip:
            return
        if tag == "a" and len(self.links) < 400:
            href = dict(attrs).get("href") or ""
            if href.startswith("https://"):
                self.links.append(href)
        if tag == "table":
            self.chart_heading = ""
        if tag == "tr":
            self.cells = []
        if tag == "title":
            self.in_title = True
        elif tag == "li" and self.parts is not None:
            self.parts.append(" ")
        elif tag in {"p", "blockquote", "h2", "h3", "td", "th", "li"}:
            self.parts = []
            self.block = tag
        elif tag == "br" and self.parts is not None:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
            return
        if tag == "title":
            self.in_title = False
        if tag == "tr" and len(self.cells) == 2:
            label, value = self.cells
            if re.match(r"^(?:chart|чарт)\b", label, re.I) and re.match(
                r"^(?:peak position|peak|высшая позиция|место)$", value, re.I
            ):
                self.chart_heading = label
            elif self.chart_heading and re.fullmatch(r"[1-9]\d{0,2}", value) and len(label) <= 100:
                self.credits.append(f"{self.chart_heading} · {label} — {value}")
            if re.fullmatch(r"(?:songwriters?|writers?|producers?|composer|written by|recorded|studio|"
                            r"автор\w*(?: текста| музыки)?|композитор|продюсер\w*|студия)(?:\(s\))?", label, re.I):
                if 1 <= len(value) <= 180:
                    self.credits.append(f"{label}: {value}")
        if self.parts is not None and tag == self.block:
            text = " ".join(re.sub(r"\[\d+\]", "", "".join(self.parts)).split())
            if tag in {"td", "th"}:
                self.cells.append(text)
            elif tag in {"h2", "h3"}:
                self.paragraphs.append("[section] " + text)
            elif tag == "li" and not re.search(r"\b(?:19|20)\d{2}\b", text) and not CALENDAR_ENTRY.match(text):
                if re.match(r"^.{2,80} [—–-] (?:songwriting|production|producer|vocals?|guitar|автор|продюсер)", text, re.I):
                    self.credits.append(text)
            elif text and not re.match(r"^(?:реклама|подписаться|advertisement|subscribe)\b", text, re.I):
                self.paragraphs.append(text)
            self.parts = None

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_title:
            self.title = (self.title + data).strip()[:200]
        elif self.parts is not None:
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


CALENDAR_ENTRY = re.compile(
    r"^(?:\d{1,2}\s+(?:[a-zа-яё]{3,})|(?:January|February|March|April|May|June|July|August|"
    r"September|October|November|December)\s+\d{1,2})\s*[–—:-]", re.I,
)


def select_fragment(
    paragraphs: list[str], year_words: re.Pattern, keywords: tuple[str, ...], *,
    work_page: bool = False, require_topic: bool = False, region: re.Pattern | None = None,
    limit: int | None = None, page_title: str = "",
) -> str:
    """Keep distinct, complete sentences with room for their dated context."""
    ranked = {}
    limit = limit or (3200 if work_page else 2000)
    topic_pattern = re.compile(r"\b(?:" + "|".join(re.escape(word) for word in keywords) + r")", re.IGNORECASE)
    section_year = None
    for paragraph in paragraphs:
        if paragraph.startswith("[section] "):
            heading = paragraph.removeprefix("[section] ").strip()
            section_year = heading if year_words.fullmatch(heading) else None
            continue
        if not re.search(r"\b(?:18|19|20)\d{2}\b", paragraph):
            if section_year:
                paragraph = f"[{section_year}] {paragraph}"
            elif year_words.search(page_title) and CALENDAR_ENTRY.match(paragraph):
                paragraph = f"[{page_title}] {paragraph}"
        if not work_page and not year_words.search(paragraph):
            continue
        if region and not region.search(paragraph):
            continue
        table_row = " · " in paragraph and ":" in paragraph
        sentences = [paragraph] if table_row else re.split(
            r"(?<=[.!?])(?<!\b[A-ZА-ЯЁ]\.)(?<!\bангл\.)(?<!\bмлн\.)\s+(?=[A-ZА-ЯЁ«“\d])", paragraph,
        )
        for index, sentence in enumerate(sentences):
            if incomplete_line(sentence) or sentence == page_title or re.match(
                r"^\d*\s*См\. |^\d+\s+[А-ЯЁ]\w+ [А-ЯЁ]\w+ [А-ЯЁ]\w+ [–—-] ", sentence
            ):
                continue
            if sentence.endswith("?") or len(sentence) < 35 or sentence.endswith(":") or len(sentence.encode("utf-8")) > limit:
                continue
            if not work_page and PERIOD_AVERAGE.search(sentence):
                continue
            if not work_page and re.search(r"\([^)]*\b[12]\d{3}\b[^)]*\s[—–]\s[^)]*\b[12]\d{3}\b[^)]*\)\s*[—–]", sentence):
                continue
            topical = len(set(match.casefold() for match in topic_pattern.findall(sentence)))
            dated = bool(year_words.search(sentence))
            if not topical and (not dated or require_topic) and not work_page:
                continue
            # Keep the adjacent dated sentence when a fact depends on the paragraph's chronology.
            excerpt = sentence
            if not dated and not work_page:
                if re.search(r"\b(?:18|19|20)\d{2}\b", sentence):
                    continue
                anchor = sentences[index - 1] if index and year_words.search(sentences[index - 1]) else None
                if not anchor or incomplete_line(anchor) or anchor.endswith("?"):
                    continue
                excerpt = f"{anchor} {sentence}"
            if region and not region.search(excerpt):
                continue
            score = 3 * dated + 2 * min(topical, 4) + significance(excerpt)
            if re.search(r"\d\s*(?:%|процент|рубл|млн|percent|million)", excerpt, re.I):
                score += 5
            if table_row:
                score += 3
            ranked.setdefault(words(excerpt), (score, len(ranked), excerpt))
    selected = []
    chosen_sentences = set()
    remaining = limit
    for _, position, excerpt in sorted(ranked.values(), key=lambda row: -row[0]):
        size = len(excerpt.encode("utf-8")) + bool(selected)
        if size > remaining or any(excerpt in item for item in chosen_sentences):
            continue
        # A longer adjacent pair supersedes its previously chosen dated anchor.
        for item in tuple(selected):
            if item[1] in excerpt:
                selected.remove(item)
                chosen_sentences.remove(item[1])
                remaining += len(item[1].encode()) + bool(selected)
        selected.append((position, excerpt))
        chosen_sentences.add(excerpt)
        remaining -= size
        if len(selected) == 7:
            break
    return "\n".join(text for _, text in sorted(selected))


class SearchLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag != "a" or not {"result__a", "result-link", "result__url"}.intersection(
            (attributes.get("class") or "").split()
        ):
            return
        href = attributes.get("href") or ""
        if href.startswith(("/l/?", "//duckduckgo.com/l/?", "https://duckduckgo.com/l/?")):
            href = parse_qs(urlsplit(href).query).get("uddg", [""])[0]
        self.urls.append(href)


class WikimediaSources:
    def __init__(self, repository: CatalogRepository):
        self.repository = repository

    def document(self, url: str, *, store=True) -> str:
        cached = self.repository.cached_document(url) if store else None
        if cached is not None:
            return cached
        remaining = SEARCH_DEADLINE.get() - monotonic()
        if remaining <= 0:
            raise requests.Timeout()
        with requests.get(
            url, headers={"User-Agent": USER_AGENT}, timeout=(min(3, remaining), min(5, remaining)),
            allow_redirects=False, stream=True,
        ) as response:
            if response.status_code != 200:
                raise requests.HTTPError(response=response)
            data = bytearray()
            for block in response.iter_content(chunk_size=65536):
                if monotonic() >= SEARCH_DEADLINE.get():
                    raise requests.Timeout()
                data.extend(block)
                if len(data) > 4_000_000:
                    raise requests.RequestException("Public document exceeds size limit")
        body = data.decode("utf-8")
        if store:
            self.repository.cache_document(url, body)
        return body

    def web_links(self, query, language, role, *, country, stats, issues, key):
        parser = SearchLinks()
        locale = "ru-ru" if language == "ru" else "uk-en" if country == "ENGLAND" else "us-en"
        address = "https://html.duckduckgo.com/html/?" + urlencode({"q": query, "kl": locale})
        body = self.document(address, store=False)
        parser.feed(body)
        urls = publisher_links(parser.urls[:30], role)
        stats[key] = len(set(parser.urls))
        stats[key + ".eligible"] = len(urls)
        if not parser.urls:
            if "anomaly-modal" in body or "challenge-form" in body:
                issues[key] = "SEARCH_UNAVAILABLE"
            elif "no-results" in body or "No results" in body:
                issues[key] = "SEARCH_NO_RESULTS"
            else:
                issues[key] = "SEARCH_UNRECOGNIZED_RESPONSE"
        elif not urls:
            issues[key] = "NO_TRUSTED_PUBLISHERS"
        return urls[:3]

    def academic_materials(self, query, year_words, keywords, geography):
        address = "https://api.openalex.org/works?" + urlencode({
            "search": query, "per-page": 8, "filter": "has_abstract:true",
            "select": "id,doi,display_name,abstract_inverted_index",
        })
        results = json.loads(self.document(address, store=False)).get("results", [])
        for item in results[:8]:
            url = item.get("doi") or item.get("id")
            if not isinstance(url, str) or not re.fullmatch(r"https://(?:doi\.org/10\.\S+|openalex\.org/W\d+)", url):
                continue
            abstract = item.get("abstract_inverted_index") or {}
            ordered = sorted((position, word) for word, positions in abstract.items() for position in positions)
            text = " ".join(word for _, word in ordered)
            fragment = select_fragment([text], year_words, keywords, require_topic=True, region=geography, limit=2000)
            if fragment:
                yield CatalogSource(source_id=url, title=item["display_name"], url=url), fragment

    def publisher_material(self, url: str, recording: CatalogRecording) -> tuple[CatalogSource, str] | None:
        target = urlsplit(url)
        publisher = PUBLISHERS.get(target.netloc)
        if target.scheme != "https" or not publisher or not re.fullmatch(publisher[1], target.path) or target.query or target.fragment:
            return None
        html = self.document(url)
        article = PublisherArticle() if target.netloc == "www.nashe.ru" else ArticleParagraphs()
        article.feed(html)
        lead = " ".join(article.paragraphs[:4]) if isinstance(article, PublisherArticle) else re.sub(r"<[^>]+>", " ", html[:8000])
        if not artist_matches(lead, recording.artist):
            return None
        fragment = song_excerpt(
            article.paragraphs, recording.title, direct=True, interview=True,
        )
        if not fragment:
            return None
        title = getattr(article, "title", "") or f"{recording.title} · {publisher[0]}"
        return CatalogSource(source_id=url, title=title, url=url), fragment

    def find(
        self, scope: ResearchScope, role: Role, control: RunControl, recording: CatalogRecording | None = None,
    ) -> SourceSearch:
        deadline = float("inf") if isinstance(scope, ClassicalScope) else monotonic() + 14
        token = SEARCH_DEADLINE.set(deadline)
        try:
            return self._find(scope, role, control, recording if role == "musicologist" else None, deadline)
        finally:
            SEARCH_DEADLINE.reset(token)

    def _find(self, scope, role, control, recording, deadline):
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
        transition = not classical and scope.country_key == "RU" and scope.year == 1991
        editorial = not classical and (bool(recording and recording.popularity_year)
                                       or any(item.popularity_year for item in self.repository.find_recordings(scope)))
        primary_region = "United Kingdom" if editorial and region == "England" else region
        area = '"РСФСР" СССР' if transition else f'"{primary_region}"'
        if transition and role == "economist":
            focus = "денежная реформа"
            keywords += ("банк", "госбанк", "кредит", "либерал", "внешнеэконом", "денеж", "ценообразован")
        elif transition and role == "political_scientist":
            focus = "референдум выборы"
            keywords += ("референдум", "соглашен", "ратифиц", "содружеств")
        query = f'{area} "{scope.year}" {focus}'
        follow_up = FOLLOW_UP[role][language == "en"]
        second_region = "Great Britain" if editorial and region == "England" else (
            "United Kingdom" if region == "England" else region
        )
        secondary_area = '"РСФСР" Россия' if transition else f'"{second_region}"'
        secondary = f'{secondary_area} "{scope.year}" {follow_up}'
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
        elif role == "cultural_expert":
            keywords += ("cinema", "broadcast", "exhibition", "novel", "audience", "fashion", "screen",
                         "theatr", "театр", "выстав", "зрител", "молодёж")
        elif role == "economist":
            keywords += ("housing", "rent", "consum", "growth", "gdp", "жиль", "аренд", "потребител", "ввп")
        unavailable = False
        queries = []
        found = set()
        issues = {}
        received = set()
        visited = set()
        ranked = []
        habsburg = classical and scope.country in {"Habsburg monarchy", "Austrian Empire"}
        preferred = (
            HABSBURG_PAGES.get(role, ()) if habsburg else
            ERA_PAGES.get((scope.country_key, scope.year), {}).get(role, ()) if not classical else ()
        )
        document_key = None
        if recording:
            document_key = recording.recording_id
            if words(recording.artist) == "кино" and words(recording.title) == "группа крови":
                document_key = "kino-1988"
            preferred = RECORDING_PAGES.get(document_key, ())
        if classical:
            region_terms = r"Vienna|Habsburg\w*|Austria\w*|Holy Roman Empire" if habsburg else None
        else:
            region_terms = REGIONS[region]
            if transition:
                region_terms += "|" + REGIONS["Россия"]
        geography = re.compile(r"\b(?:" + region_terms + r")\b", re.IGNORECASE) if region_terms else None
        surrounding_years = re.compile(r"\b(?:" + "|".join(map(str, range(scope.year - 4, scope.year + 1))) + r")\b")
        topic = re.compile(r"\b(?:" + "|".join(map(re.escape, keywords)) + r")", re.IGNORECASE)
        canonical = SCORES[scope.work_id] if classical and role == "musicologist" else None
        if music_subject:
            title_query, artist_query = (value.replace('"', ' ').strip() for value in music_subject)
            if recording:
                marker = "песня" if language == "ru" else "song"
                release = recording.first_release_year if recording.popularity_year else recording.release_year
                subject = f'"{title_query}" "{artist_query}"'
                primary = marker if editorial else MUSIC_HISTORY_SEARCH[language]
                alternate = MUSIC_HISTORY_SEARCH[language] if editorial else marker
                plans = [
                    (language, f"{subject} {primary}"),
                    (language, f"{subject} {alternate}" + (f" {release}" if release else "")),
                ]
            else:
                plans = [
                    (lang, f'"{title_query}" "{artist_query}" ({MUSIC_HISTORY_SEARCH[lang]})')
                    for lang in (language, "en" if language == "ru" else "ru")
                ]
        else:
            plans = [(language, item) for item in ((query,) if classical else (query, secondary))]

        provider_counts = {}
        references = []
        if not classical:
            for title, url in INSTITUTIONAL_PAGES.get((scope.country_key, scope.year, role), ()):
                if monotonic() >= deadline:
                    break
                control.checkpoint()
                provider_counts["institutions"] = provider_counts.get("institutions", 0) + 1
                found.add(url)
                visited.add(url)
                try:
                    article = ArticleParagraphs()
                    article.feed(self.document(url))
                except (requests.RequestException, ValueError) as error:
                    issues[url] = provider_error(error)
                    unavailable = True
                    continue
                received.add(url)
                fragment = select_fragment(article.paragraphs, year_words, keywords, require_topic=True)
                if fragment:
                    ranked.append((24, CatalogSource(source_id=url, title=title, url=url), fragment, None))
                else:
                    issues[url] = "TOPIC_OR_PERIOD_MISMATCH" if article.paragraphs else "SOURCE_EXTRACTION_FAILED"

        if recording:
            for url in SONG_DOCUMENTS.get(document_key, ())[:2]:
                if monotonic() >= deadline:
                    break
                control.checkpoint()
                provider_counts["discography"] = provider_counts.get("discography", 0) + 1
                found.add(url)
                visited.add(url)
                try:
                    material = self.publisher_material(url, recording)
                except (requests.RequestException, ValueError) as error:
                    issues[url] = provider_error(error)
                    unavailable = True
                    continue
                received.add(url)
                if material:
                    source, fragment = material
                    found.add(str(source.url))
                    ranked.append((50, source, fragment, "composition"))
                else:
                    issues[url] = "MISSING_RECORDING_SUBJECT"

        refinement = None
        before = []
        limit = 5 if editorial else 3
        for index, (lang, search_query) in enumerate(plans):
            if monotonic() >= deadline:
                break
            round_end = deadline - 5 if editorial and not index else deadline
            SEARCH_DEADLINE.set(round_end)
            before, intents, publishers = select_documents(ranked, limit)
            if index:
                reason = refinement_reason(before, intents, publishers, recording)
                if not reason:
                    break
                refinement = reason
            if editorial:
                web_language = lang
                web_query = search_query
                if not recording and index:
                    web_query += " архив" if language == "ru" else " archive"
                elif not recording:
                    search_query = f"{scope.year} in {primary_region} {english.split()[0]}" if lang == "en" else (
                        f"{scope.year} год {area} {russian.split()[-1]}"
                    )
                if recording:
                    subject = f'"{artist_query}" "{title_query}"'
                    if "creation" not in intents:
                        if index:
                            suffix = "интервью как написали песню" if language == "ru" else "songwriter recording interview"
                        else:
                            suffix = "история создания песни" if language == "ru" else "story behind the song"
                    elif "impact" not in intents:
                        suffix = ("популярность" if language == "ru" else "chart history") + f" {primary_region} {scope.year}"
                    elif "sound" not in intents:
                        suffix = "звучание аранжировка" if language == "ru" else "production arrangement"
                    else:
                        suffix = "интервью продюсер" if language == "ru" else "producer interview"
                    web_query = f"{subject} {suffix}"
                    if index and language == "ru" and not before and re.search("[a-zA-Z]", title_query):
                        web_language = "en"
                        web_query = f'"{latin_name(artist_query.lower())}" "{title_query}" recording interview'
                    if index and web_query == initial_web_query:
                        web_query = f"{subject} " + ("музыкальная критика" if language == "ru" else "music review")
                    if not index:
                        initial_web_query = web_query
                    if index and before and "creation" not in intents:
                        search_query = f"{subject} " + ("запись песни" if language == "ru" else "writing and recording")
                control.checkpoint()
                queries.append(f"Web{' follow-up' if index else ''}: {web_query}")
                web_key = f"duckduckgo.{index + 1}"
                provider_counts[web_key] = 0
                try:
                    urls = self.web_links(web_query, web_language, role, country=scope.country_key,
                                          stats=provider_counts, issues=issues, key=web_key)
                    if issues.get(web_key) in {"SEARCH_UNAVAILABLE", "SEARCH_UNRECOGNIZED_RESPONSE"}:
                        unavailable = True
                except (requests.RequestException, ValueError) as error:
                    unavailable = True
                    urls = ()
                    issues[web_key] = provider_error(error)
                # Independent fallback: follow publisher citations on the first round's pages.
                if index:
                    links = publisher_links(references, role)
                    provider_counts["publisher_references"] = len(links)
                    urls = tuple(dict.fromkeys((*links[:2], *urls, *links[2:])))
                found.update(urls)
                fetched = 0
                for url in urls:
                    if monotonic() >= round_end - 1 or fetched >= 3:
                        break
                    host = publisher_id(url)
                    if url in visited:
                        continue
                    if host in publishers and not (recording and "creation" not in intents):
                        issues[url] = "PUBLISHER_ALREADY_COVERED"
                        continue
                    control.checkpoint()
                    visited.add(url)
                    fetched += 1
                    try:
                        article = ArticleParagraphs()
                        article.feed(self.document(url, store=False))
                    except (requests.RequestException, ValueError) as error:
                        unavailable = True
                        issues[url] = provider_error(error)
                        continue
                    received.add(url)
                    if not article.paragraphs:
                        issues[url] = "SOURCE_EXTRACTION_FAILED"
                        continue
                    entity = None
                    if recording:
                        lead = " ".join([article.title, *article.paragraphs[:6]])
                        if not artist_matches(lead, recording.artist):
                            issues[url] = "ARTIST_MISMATCH"
                            continue
                        dedicated = names_song(article.title, recording.title) or (
                            artist_matches(article.title, recording.artist)
                            and f" {words(recording.title)} " in f" {words(article.title)} "
                            and not re.search(rf"\b{ALBUM_NAME}\b", article.title, re.I)
                        )
                        lines = article.paragraphs + ["[section] credits", *article.credits] if dedicated else article.paragraphs
                        fragment = song_excerpt(lines, recording.title, direct=dedicated,
                                                dedicated=dedicated, interview=True, market=geography)
                        entity = "composition"
                    else:
                        anchored = geography and geography.search(article.title)
                        fragment = select_fragment(article.paragraphs, year_words, keywords, require_topic=True,
                                                   region=None if anchored else geography, limit=2800,
                                                   page_title=article.title)
                    if not fragment:
                        issues[url] = "MISSING_RECORDING_SUBJECT" if recording else "TOPIC_OR_PERIOD_MISMATCH"
                        continue
                    breadth = len({match.casefold() for match in topic.findall(fragment)})
                    source = CatalogSource(source_id=url, title=article.title[:200] or host, url=url)
                    ranked.append((19 + min(breadth, 6), source, fragment, entity))
                    publishers.add(host)
            if monotonic() >= round_end:
                continue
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
            except requests.RequestException as error:
                issues[f"wikipedia.{index + 1}"] = provider_error(error)
                pages, unavailable = [], True
            except (ValueError, KeyError, TypeError):
                issues[f"wikipedia.{index + 1}"] = "SOURCE_EXTRACTION_FAILED"
                pages, unavailable = [], True
            hits = {
                page["key"]: page for page in pages[:4]
                if isinstance(page, dict) and isinstance(page.get("key"), str)
                and 0 < len(page["key"]) <= 300 and isinstance(page.get("title"), str) and page["title"]
            }
            provider_counts[f"wikipedia.{index + 1}"] = len(hits)
            found.update((lang, page.get("id") if type(page.get("id")) is int else key) for key, page in hits.items())
            for key in known_pages:
                hits.setdefault(key, {"key": key, "title": key.replace("_", " ")})
            pool = known_pages if canonical and known_pages else dict.fromkeys((*known_pages, *hits))
            remaining = max(0, 5 - len(visited)) if music_subject and not recording else 4
            for key in [key for key in pool if (lang, key) not in visited][:min(4, remaining)]:
                if monotonic() >= round_end:
                    break
                control.checkpoint()
                visited.add((lang, key))
                page = hits[key]
                title = page["title"]
                page_id = page.get("id")
                url = root + (f"/?curid={page_id}" if type(page_id) is int else "/wiki/" + quote(key, safe=""))
                issues[url] = "TOPIC_OR_PERIOD_MISMATCH"
                if re.search(r"disambiguation|значения\)", title, re.IGNORECASE):
                    continue
                if recording and key not in preferred and re.search(r"\((?:film|фильм|covers?|versions)\b", title, re.IGNORECASE):
                    continue
                try:
                    article = ArticleParagraphs()
                    article.feed(self.document(base + "/page/" + quote(key, safe="") + "/html"))
                except (requests.RequestException, ValueError) as error:
                    issues[url] = provider_error(error)
                    unavailable = True
                    continue
                received.add(url)
                if editorial and not index:
                    references.extend(article.links)
                if not article.paragraphs:
                    issues[url] = "SOURCE_EXTRACTION_FAILED"
                    continue
                entity: MusicEntity | None = None
                paragraphs = article.paragraphs
                if recording:
                    match = song_page(title, paragraphs + ["[section] credits", *article.credits], recording)
                    if not match:
                        issues[url] = "MISSING_RECORDING_SUBJECT"
                        continue
                    entity, fragment = match
                elif canonical:
                    if key != canonical or lang != language:
                        lead = f" {words(' '.join(paragraphs[:3]))} "
                        if words(title.split(" (")[0]) != words(title_query) or f" {words(artist_query)} " not in lead:
                            continue
                    entity = "classical_work"
                anchored = key in known_pages or bool(geography and geography.search(title))
                if not recording:
                    fragment = select_fragment(
                        paragraphs, surrounding_years if habsburg and anchored else year_words, keywords,
                        work_page=bool(entity),
                        require_topic=role == "economist" or (
                            key not in known_pages and role in {"cultural_expert", "political_scientist"}
                        ),
                        region=geography if not anchored and not entity else None,
                        page_title=title,
                    )
                if not fragment:
                    continue
                issues.pop(url, None)
                source_id = f"wikipedia-{lang}-{page_id if type(page_id) is int else key}"
                source = CatalogSource(source_id=source_id, title=f"{title} · Wikipedia (CC BY-SA)", url=url)
                breadth = len({match.casefold() for match in topic.findall(fragment)})
                score = 10 * (entity in {"composition", "classical_work"}) + 6 * (key in known_pages) + 3 * anchored + min(breadth, 6)
                if recording and entity == "composition":
                    score += 12
                ranked.append((score, source, fragment, entity))
            if editorial and index and role in {"historian", "economist", "political_scientist"} and monotonic() < deadline - 2:
                documents, _, publishers = select_documents(ranked, limit)
                if len(publishers) < 2:
                    control.checkpoint()
                    academic_query = f"{primary_region} {scope.year} {english}"
                    provider_counts["openalex"] = 0
                    queries.append(f"OpenAlex: {academic_query}")
                    try:
                        for source, fragment in self.academic_materials(academic_query, year_words, keywords, geography):
                            provider_counts["openalex"] += 1
                            found.add(str(source.url))
                            received.add(str(source.url))
                            ranked.append((6, source, fragment, None))
                    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as error:
                        issues["openalex"] = provider_error(error)
                        unavailable = True

        materials = []
        documents, intents, publishers = select_documents(ranked, limit)
        selected = {source.source_id for source, _, _ in documents}
        for _, source, _, _ in ranked:
            if source.source_id not in selected:
                issues[str(source.url)] = "DUPLICATE_OR_LOWER_RANK"
        scope_suffix = f"-{uuid4().hex[:12]}" if editorial else ""
        for source, fragment, entity in documents:
            fields = dict(evidence_id=f"W-{ROLE_CODES[role]}{len(materials) + 1}{scope_suffix}", source_id=source.source_id,
                          role=role, fragment=fragment, year=scope.year)
            if entity:
                fields.update(music_entity=entity, music_recording_id=recording.recording_id if recording else None)
            evidence = ClassicalEvidence(**fields, work_id=scope.work_id) if classical else Evidence(
                **fields, country_key=scope.country_key,
            )
            materials.append((source, evidence))
        discovered_urls = {value for value in found if isinstance(value, str)}
        for value in found:
            if isinstance(value, tuple):
                lang, page = value
                route = f"/?curid={page}" if type(page) is int else "/wiki/" + quote(page, safe="")
                discovered_urls.add(f"https://{lang}.wikipedia.org{route}")
        discovered_urls.update(received)
        shortfall = refinement_reason(documents, intents, publishers, recording)
        if not documents:
            if not discovered_urls:
                shortfall = "SOURCE_FETCH_FAILED" if unavailable else "SEARCH_NO_RESULTS"
            elif not received and unavailable:
                shortfall = "SOURCE_FETCH_FAILED"
            elif received and all(issues.get(url) == "SOURCE_EXTRACTION_FAILED" for url in received):
                shortfall = "SOURCE_EXTRACTION_FAILED"
            else:
                shortfall = "ALL_SOURCES_FILTERED"
        if monotonic() >= deadline and shortfall:
            issues["budget"] = "SEARCH_TIME_LIMIT"
        if documents and not recording:
            intents.add(role)
        added = len(selected - {source.source_id for source, _, _ in before}) if refinement else 0
        if recording:
            expected = set(INTENTS)
        else:
            expected = set(ERA_TOPICS.get(role, {}))
            selected_text = "\n".join(fragment for _, fragment, _ in documents)
            intents.update(name for name, pattern in ERA_TOPICS.get(role, {}).items()
                           if re.search(r"\b(?:" + pattern + ")", selected_text, re.I))
        for url in discovered_urls - received:
            issues.setdefault(url, "TIME_LIMIT" if monotonic() >= deadline else "NOT_SELECTED_FOR_FETCH")
        stop = "TIME_LIMIT" if monotonic() >= deadline else "ROUNDS_EXHAUSTED" if shortfall else "COVERED"
        return SourceSearch(
            tuple(queries), len(discovered_urls), materials, unavailable, tuple(sorted(discovered_urls)),
            tuple(sorted(received)), tuple(issues.items()), tuple(sorted(intents)), refinement, added, shortfall,
            tuple(provider_counts.items()), tuple(sorted(expected - intents)), stop,
        )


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
        self._contexts: dict[Role, tuple[Evidence, ...]] = {}

    def bind_context(self, role: Role, rows: list[dict]) -> None:
        model = ClassicalEvidence if isinstance(self.scope, ClassicalScope) else Evidence
        self._contexts[role] = tuple(model.model_validate(row) for row in rows)

    def verification_evidence(self, request: ResearchScope, role: Role):
        return self._contexts.get(role, ()) if request == self.scope else ()

    def collect(self, provider: WikimediaSources, control: RunControl, roles: tuple[Role, ...] | None = None) -> None:
        if roles is None:
            roles = TypeAdapter(Role).json_schema()["enum"]
        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = {
                role: executor.submit(provider.find, self.scope, role, control, self.recording if role == "musicologist" else None)
                for role in roles
            }
            for role, job in jobs.items():
                self._add_search(role, job.result())

    def collect_role(self, provider: WikimediaSources, control: RunControl, role: Role) -> None:
        search = provider.find(self.scope, role, control, self.recording if role == "musicologist" else None)
        self._add_search(role, search)

    def _add_search(self, role: Role, search: SourceSearch) -> None:
        self.searches[role] = search
        self.materials[role] = [evidence for _, evidence in search.materials]
        for source, _ in search.materials:
            self.sources.setdefault(source.source_id, source)
        if search.unavailable:
            self.unavailable.append(role)

    def find_evidence(self, request: ResearchScope, role: Role):
        if request != self.scope:
            return []
        curated = self.catalog.find_evidence(request, role) if isinstance(request, EraRequest) else []
        if role != "musicologist":
            curated = [item for item in curated if item.music_recording_id is None and item.music_entity is None]
        if self.recording and role == "musicologist":
            subject = f" {words(self.recording.title)} "
            curated = [
                item for item in curated
                if item.evidence_id in self.recording.evidence_ids
                and subject in f" {words(item.fragment)} "
                and (item.music_entity not in {"album", "artist"} or names_song(item.fragment, self.recording.title))
            ]
        external = self.materials.get(role, [])
        if role == "musicologist":
            return [*external, *curated]
        return [*curated, *external]

    def context_recordings(self, request: ResearchScope, selected_evidence: list[str]):
        recordings = self.find_recordings(request)
        if not self.recording:
            return recordings
        matching = [item.evidence_id for item in self.find_evidence(request, "musicologist")
                    if item.evidence_id in selected_evidence and item.music_entity not in {"album", "artist"}]
        # Research citations describe the selection. Catalog provenance remains in SQLite.
        return [self.recording.model_copy(update={"evidence_ids": matching})] if matching and recordings else []

    def find_recordings(self, request: ResearchScope):
        if request != self.scope or not isinstance(request, EraRequest):
            return []
        return [self.recording] if self.recording else self.catalog.find_recordings(request)

    def get_source(self, source_id: str):
        return self.sources.get(source_id) or self.catalog.get_source(source_id)
