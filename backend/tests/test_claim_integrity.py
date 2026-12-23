"""A.4 regression cases from replay 894b176f-f80b-42d2-a902-070360c8ef5c."""

import json

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import Claim
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.graph import CheckedClaim, ResearchOrchestrator
from backend.app.agents.llm import FakeLLM, LLMReply, ToolCall
from backend.app.agents.locator import addresses
from backend.app.agents.runtime import atomic_claims
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.research_sources import ResearchLibrary
from backend.app.replay_research import load_run
from backend.tests.test_evidence_repair import CONTROL, ERA, checker, claim


def allowed(item, fragment):
    result = checker(item.role, fragment, [{"id": 1, "verdict": "SUPPORTED"}]).check(ERA, item)
    return CheckedClaim(item, result).publishable


def test_t1_semantic_integrity():
    cases = [
        ("musicologist", "Песня «Группа крови» стала одной из самых известных композиций группы «Кино» после выхода фильма «Игла», снятого режиссёром Рашидом Нугмановым.",
         "Песня Виктора Цоя «Группа крови» звучит в финале художественного фильма «Игла», снятого режиссёром Рашидом Нугмановым.",
         "Песня «Группа крови» звучит в финале фильма «Игла»."),
        ("historian", "Оба корабля вернулись на Землю в декабре того же года.",
         "- 29 августа — в СССР произведён запуск космического корабля «Союз ТМ-6», приземление 21 декабря 1988 года.",
         "Корабль «Союз ТМ-6» приземлился 21 декабря 1988 года."),
        ("political_scientist", "В декабре 1988 года Совет Министров СССР принял постановление о мерах по ускорению социально-экономического развития Нагорно-Карабахской автономной области на период 1988-1995 годов.",
         "ЦК КПСС и Совет Министров СССР в срочном порядке принимают Постановление «О мерах по ускорению социально-экономического развития Нагорно-Карабахской автономной области Азербайджанской ССР в 1988—1995 годах».",
         "ЦК КПСС и Совет Министров СССР приняли постановление о развитии Нагорно-Карабахской автономной области."),
    ]
    for role, bad, line, good in cases:
        assert not allowed(claim(role, bad), line)
        assert allowed(claim(role, good), line)
    assert not allowed(claim("historian", "Корабли «Союз ТМ-5» и «Союз ТМ-6» вернулись в декабре 1988 года."), cases[1][2])
    assert not allowed(claim("historian", "Корабль «Союз ТМ-6» вернулся в августе 1988 года."), cases[1][2])


def test_t2_creation_pipeline():
    repo = CatalogRepository(readonly=True)
    era, song, provider = load_run(repo, "ef4a5909-3a29-4b55-855e-8536ab141bfa")
    role = "musicologist"
    library = ResearchLibrary(repo, era, song)
    library.collect_role(provider, CONTROL, role)
    assert library.searches[role].external_calls == 0
    book = next(e for e in library.materials[role] if "Разлоговой" in e.fragment)
    assert book.evidence_id == "ev-e5abbe3c751fdbdc4aa9"
    assert "партии баса и гитары" in book.fragment and "включал запись" in book.fragment
    texts = [
        "По словам Юрия Каспаряна, Цой сам придумал партии баса и гитары для песни «Группа крови».",
        "По словам Юрия Каспаряна, Цой демонстрировал музыкантам новые песни, включая запись, как описано в истории песни «Группа крови».",
        "По воспоминаниям Наталии Разлоговой, Цой спел ей песню «Группа крови» в начале 1987 года в Ялте.",
    ]
    claims = [Claim(claim_id=str(i), role=role, text=text, music_entity="composition",
                    music_category="composition_creation", evidence_ids=[book.evidence_id],
                    recording_id=song.recording_id) for i, text in enumerate(texts)]
    def draft(items):
        return LLMReply(content=json.dumps({"role": role, "status": "ok", "claims": [
            item.model_dump(include={"text", "music_category", "music_entity"}) for item in items
        ]}))

    class Writer(FakeLLM):
        supports_result_repair = True

        def complete(self, messages, **kwargs):
            if self.calls:
                payload = json.loads(next(m["content"] for m in messages if m["role"] == "function"))
                row = next(e for e in payload["evidence"] if e["fragment"] == book.fragment)
                assert row["review_first"] and row["fragment"] == book.fragment
                assert "fragment_ids" not in row and "evidence_id" not in row
            return super().complete(messages, **kwargs)

    writer = Writer([LLMReply(tool_call=ToolCall("search_catalog", era.model_dump())),
                     draft([claims[0].model_copy(update={"text": texts[0].split(", ")[1]})]), draft(claims)])
    replies = [{"id": i + 1, "verdict": "SUPPORTED"} for i in range(len(claims))]
    class Judge(FakeLLM):
        def complete(self, messages, tools, **kwargs):
            options = tools[0]["parameters"]["properties"]["verdicts"]["items"]["properties"]
            assert set(options) == {"id", "verdict"}
            assert book.evidence_id not in messages[1]["content"]
            return super().complete(messages, tools, **kwargs)

    judge = Judge([LLMReply(tool_call=ToolCall("submit_verdicts", {"verdicts": replies}))])
    judge.supports_verdict_batch = True
    result = ResearchOrchestrator(ContextBuilder(library), lambda _: writer,
                                  factchecker=FactChecker(library, judge, require_music_classification=True),
                                  active_roles=(role,)).run(era)
    assert [c.text for c in result.published_claims] == texts
    assert all(c.music_category == "composition_creation" for c in result.published_claims)
    assert judge.calls == 1 and writer.calls == 3


def test_t3_locator_integrity():
    text = "В 1990 году открылась выставка."
    item = claim("historian", text)
    assert allowed(item, text)
    assert not allowed(item.model_copy(update={"evidence_ids": ["unknown"]}), text)
    assert addresses("ev", text) != addresses("other", text)
    assert addresses("ev", text) != addresses("ev", text + " Изменение.")


def test_t4_atomic_integrity():
    draft = claim("historian", "В 1970 году фильм «Север» вышел на экраны. В том же году он получил приз.")
    atoms = atomic_claims(draft)
    assert len(atoms) == 2 and atoms[1].text == "В 1970 году фильм «Север» получил приз."
    assert allowed(atoms[1], atoms[1].text)
    for sentence in ("Также она звучала в эфире.", "Оба корабля вернулись в декабре.", "В том же году прошёл фестиваль."):
        assert not allowed(claim("historian", sentence), sentence)
    ambiguous = claim("historian", "Фильм «Север» и фильм «Юг» вышли в прокат. Он получил приз.")
    assert not allowed(atomic_claims(ambiguous)[1], ambiguous.text)
    mixed = claim("historian", "В 1970 году фильм «Север» и фильм «Юг» вышли в прокат. В том же году он получил приз.")
    assert not allowed(atomic_claims(mixed)[1], mixed.text)
