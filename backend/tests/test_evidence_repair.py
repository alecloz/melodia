"""A.3 only. Short excerpts from the saved run and isolated SQLite databases."""

from contextlib import closing
import json
from types import SimpleNamespace
from uuid import uuid4

from backend.app.agents.contracts import Claim, EraRequest, Evidence
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.graph import CheckedClaim
from backend.app.agents.llm import FakeLLM, LLMReply, ToolCall
from backend.app.agents.observability import RunControl
from backend.app.agents.runtime import atomic_claims
from backend.app.catalog.repository import CatalogRecording, CatalogRepository, CatalogSource
from backend.app.catalog.research_sources import select_documents
from backend.app.catalog.search_api import Document, SearchSources, extract
from backend.app.replay_research import extract_contexts, load_run


ERA = EraRequest(country_key="RU", year=1988)
SONG = CatalogRecording(recording_id="song", title="Группа крови", artist="Кино",
                        country_key="RU", release_year=1988, evidence_ids=["song-evidence"])
CONTROL = RunControl(lambda _: None)
BIB = "Аганбегян А.Г. Советская экономика — взгляд в будущее. — М., 1988."
INDEX = "По данным Госкомстата СССР, индекс цен государственной и кооперативной торговли в 1988 году"
BOOK = ("Как известно, Цой показывал музыкантам «КИНО» новую песню, когда она была готова. "
        "Так, например, получилось и с песней «Группа крови». По словам Юрия Каспаряна, "
        "Цой придумал партии баса и гитары сам.")
INTERVIEW = "Некоторые песни были практически готовы, как «Группа крови», например. Там и вступление, и соло уже Виктор принес."
DECISION = "Президиум Верховного Совета СССР принял указ о несоответствии закона Эстонской ССР Конституции СССР."
POLITICS = ("В 1988 году были приняты указы, регулирующие проведение собраний и митингов, а также расширяющие "
            "полномочия внутренних войск при охране общественного порядка. Также Верховный Совет СССР признал "
            "несоответствующими Конституции законы Эстонской ССР. В декабре 1988 года Горбачёв заявил о "
            "необходимости социалистического плюрализма мнений. Началась избирательная кампания по выборам народных депутатов СССР.")


def document(content, title="СССР 1988", host="example.org"):
    return Document(provider="exa", query="local", title=title, url=f"https://{host}/article",
                    content=content, retrieved_at="2025-01-01")


def test_t1_rank_track_testimony():
    documents = [
        document("Текст песни Кино — Группа крови", "Кино — Группа крови VHS Remix", "video.org"),
        document(BOOK, "Виктор Цой. Виталий Калгин", "book.org"),
        document(INTERVIEW, "Интервью о группе Кино и альбоме", "radio.org"),
        document("Альбом «Группа крови» группы Кино записан в студии.", "Кино. Интервью об альбоме", "album.org"),
    ]
    rows = [extract(doc, ERA, "musicologist", SONG) for doc in documents]
    assert not rows[0] and not rows[3]
    selected = select_documents([row for row in rows if row], 2)[0]
    assert {row[0].url.host for row in selected} == {"book.org", "radio.org"}
    assert "партии баса и гитары" in rows[1][2] and "соло" in rows[2][2]


def test_t2_extract_records():
    body = INDEX + " \nсоставил к 1985 году 104%."
    fact = extract(document(body + "\nЛитература 1. " + BIB), ERA, "economist", None)[2]
    assert fact == body.replace(" \n", " ")
    assert not extract(document(INDEX), ERA, "economist", None)
    assert not extract(document(BIB), ERA, "economist", None)
    table = ("| Фильм | Жанр | Прокат в СССР | Зрители (млн)<sup>1</sup> |\n|---|---|---|---|\n"
             "| Маленькая Вера | драма | 1988 | 56 |\n| Кинг-Конг жив (англ. King Kong Lives, 1986) | приключения | 1988 | 55,2 |")
    lines = extract(document(table), ERA, "cultural_expert", None)[2].splitlines()
    assert len(lines) == 2 and "Вера" in lines[0] and "56" in lines[0] and "Кинг" not in lines[0]
    assert "Кинг-Конг жив" in lines[1] and "55,2" in lines[1] and "Вера" not in lines[1]
    film = claim("cultural_expert", "Фильм «Маленькая Вера» собрал 56 миллионов зрителей в СССР в 1988 году.")
    for pos in (1, 2):
        verified = checker(film.role, lines[pos - 1], positive()).check(ERA, film)
        assert CheckedClaim(film, verified).publishable == (pos == 1)
    event = "Новый импульс развитию политических событий дала XIX партийная конференция КПСС, состоявшаяся в 1988 г."
    story = extract(document(event + "\n" + event + " Доклад призывал провести реформу политической системы."),
                    ERA, "political_scientist", None)[2]
    assert story.count("XIX") == 1 and "реформу" in story


def claim(role, text, key="c1"):
    return Claim(claim_id=key, text=text, role=role, evidence_ids=["ev"],
                 recording_id="song" if role == "musicologist" else None)


def checker(role, fragment, verdicts):
    source = CatalogSource(source_id="doc", title="Источник", url="https://example.org/doc")
    ev = Evidence(**ERA.model_dump(), role=role, evidence_id="ev", fragment=fragment, source_id="doc")
    library = SimpleNamespace(find_evidence=lambda *_: [ev], get_source=lambda _: source, find_recordings=lambda _: [SONG])
    rows = verdicts if isinstance(verdicts, list) else [verdicts]
    call = ToolCall("submit_verdicts", {"verdicts": rows})
    model = FakeLLM([LLMReply(tool_call=call)])
    model.supports_verdict_batch = True
    return FactChecker(library, model)


def positive(key=1):
    return {"id": key, "verdict": "SUPPORTED"}


def test_t3_reject_false_support_and_validate_exact_location():
    film = "Песня Виктора Цоя «Группа крови» звучит в финале художественного фильма «Игла»."
    fame = "Песня «Группа крови» стала известна благодаря использованию в фильме «Игла»."
    cases = [
        ("economist", INDEX + " оставался высоким.", BIB, "NO_SUBSTANTIVE_EVIDENCE"),
        ("economist", INDEX + " оставался высоким.", INDEX + " составил к 1985 году 104%.", "MISSING_ASSESSMENT"),
        ("musicologist", "Песня «Группа крови» получила признание критиков и исполнялась многими рок-музыкантами.",
         "Кавер-версии песни «Группа крови» сделали многие отечественные и зарубежные рок-музыканты.", "MISSING_CRITICAL_RECEPTION"),
        ("musicologist", fame, film, "MISSING_RECOGNITION"),
        ("political_scientist", "Верховный Совет СССР признал несоответствующими Конституции законы Эстонской ССР.",
         DECISION, "DECISION_BODY_MISMATCH"),
    ]
    for role, text, fragment, issue in cases:
        item = claim(role, text)
        result = checker(role, fragment, positive()).check(ERA, item)
        assert result.reason_code == issue and result.verdict.status == "insufficient"
        assert not CheckedClaim(item, result).publishable
    item = claim("musicologist", fame)
    result = checker(item.role, film + "\n" + fame, positive()).check(ERA, item)
    assert CheckedClaim(item, result).publication_status == "verified"


def test_t4_refine_and_bound_calls(tmp_path, monkeypatch):
    for name in ("EXA_API_KEY", "TAVILY_API_KEY"):
        monkeypatch.setenv(name, "offline")
    monkeypatch.setenv("SEARCH_PRIMARY_PROVIDER", "exa")
    monkeypatch.setenv("SEARCH_FALLBACK_PROVIDER", "tavily")
    prices = [{"url": f"https://price{i}.org/one", "title": "СССР 1988",
               "text": f"В 1988 году цены на товары в СССР выросли на {i}%."} for i in (2, 3, 4)]
    income = [{"url": "https://income.org/doc", "title": "СССР 1988",
               "text": "В 1988 году доходы населения СССР выросли на 4%."}]
    for index, (responses, expected) in enumerate([
        ([(prices, None), (income, None)], ["exa", "exa"]),
        ([(prices, None), ([], None), ([], None)], ["exa", "exa", "tavily"]),
        ([([], "HTTP_429"), ([dict(row, content=row["text"]) for row in prices + income], None)], ["exa", "tavily"]),
    ]):
        calls = []

        def fetch(provider, key, query, *_):
            calls.append(provider)
            return responses.pop(0)

        monkeypatch.setattr("backend.app.catalog.search_api.fetch", fetch)
        api = SearchSources(CatalogRepository(tmp_path / f"{index}.db"))
        search = api.find(ERA, "economist", CONTROL)
        assert calls == expected and search.external_calls == len(expected)
        if index != 2:
            assert search.refinement_reason and search.queries[0] != search.queries[1]
        assert ("income" in search.coverage) == (index != 1)
        if index != 1:
            assert api.find(ERA, "economist", CONTROL).external_calls == 0


def test_t5_split_events_before_batch():
    items = atomic_claims(claim("political_scientist", POLITICS))
    assert len(items) == len({item.claim_id for item in items}) == 5
    assert "митингов" in items[0].text and "войск" not in items[0].text and "войск" in items[1].text
    assert "Верховный Совет" in items[2].text and "Горбачёв" in items[3].text and "кампания" in items[4].text
    model = checker(items[0].role, DECISION, [positive(i + 1) for i in range(len(items))])
    results = model.check_batch(ERA, items, control=CONTROL, call_number=1)
    assert [r.verdict.claim_id for r in results] == [c.claim_id for c in items]
    assert results[2].reason_code == "DECISION_BODY_MISMATCH" and model.llm.calls == 1
    assert len(atomic_claims(claim("historian", "В 1988 году А. Б. Волков открыл выставку в Москве и области."))) == 1


def test_t6_exact_batch_identity(monkeypatch):
    monkeypatch.setenv('FACTCHECK_MODE', 'strict')
    text = "В 1988 году доходы населения СССР выросли на 4%."
    items = [claim("economist", text, key) for key in ("first", "other")]

    def published(rows):
        results = checker("economist", text, rows).check_batch(ERA, items, control=CONTROL, call_number=1)
        return [CheckedClaim(c, v).publishable for c, v in zip(items, results)]

    a, b = positive(1), positive(2)
    assert published([b, a]) == [True, True]
    assert published([dict(a, id=99), b]) == [False, True]
    assert published([a, a, b]) == [False, True]
    assert published([dict(b, item=0), dict(a, item=1)]) == [False, False]


def test_t7_replay_only_saved_run(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected search")

    monkeypatch.setattr("backend.app.catalog.search_api.fetch", forbidden)
    path = tmp_path / "catalog.db"
    repository = CatalogRepository(path)
    role = "economist"
    key = json.dumps(["RU", 1988, role, ""])
    doc = document(INDEX + "\nсоставил к 1985 году 104%.")
    run_id = uuid4()
    run = {**ERA.model_dump(), "agents": [{"role": role, "discovered_urls": [str(doc.url)]}]}
    with closing(repository._connect()) as db, db:
        db.execute("INSERT INTO research_runs VALUES (?, ?, ?, ?, ?)", ("owner", str(run_id), 1, "old", json.dumps(run)))
        for row in [doc, document("В 1988 году в СССР цены на товары выросли на 7%.", host="later.org")]:
            db.execute("INSERT INTO research_documents VALUES (?, ?, ?, ?, ?)",
                       (key, row.provider, row.query, row.version, row.model_dump_json()))
        db.execute("INSERT INTO research_evidence VALUES (?, ?, ?)", (key, "passages-1", BIB))
    repo = CatalogRepository(path, readonly=True)
    context, = extract_contexts(repo, *load_run(repo, run_id))
    assert context["external_calls"] == 0 and context["documents"] == 1
    assert "104%" in context["evidence"][0]["fragment"] and not context["missing_urls"]
    with closing(repo._connect()) as db:
        assert db.execute("SELECT payload FROM research_evidence").fetchall() == [(BIB,)]
        assert db.execute("SELECT count(*) FROM research_documents").fetchone()[0] == 2
