import pytest

from backend.app.agents.contracts import Claim, EraRequest, Evidence
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.llm import FakeLLM, LLMReply, ToolCall
from backend.app.catalog.repository import CatalogRecording, CatalogRepository, CatalogSource


ERA = EraRequest(country_key="RU", year=1988)
SONG = "Контур"
CHRONOLOGY = "Песня «Контур» была написана в 1986 году. Сингл вышел в 1988 году."
PREMIERE = "Песня «Контур» впервые прозвучала в 1987 году на фестивале. Публика встретила её сдержанно."
ALBUM_RELEASE = "Альбом группы «Кино» «Группа крови» был выпущен в 1988 году."
ARRANGEMENT = "По воспоминаниям участников, инструментальные партии «Контура» сочинил вокалист. Аранжировку меняли во время репетиций."
RECORDING = "В 1987 году трио записало песню «Контур» в студии. Партии баса и ударных записали одновременно."
RECOLLECTION = "Музыкант вспоминал, что предложил группе название «Контур», и предположил, что разговор вдохновил автора песни."


@pytest.mark.parametrize(("draft", "category", "entity", "fragment", "document_entity", "reason"), [
    pytest.param(
        "Сингл «Подмена» вышел в 1988 году.", "release", "recording",
        CHRONOLOGY, "composition", "MISSING_RECORDING_SUBJECT", id="foreign-title",
    ),
    pytest.param(
        "Сингл «Контур» группы «Другой коллектив» вышел в 1988 году.", "release", "recording",
        CHRONOLOGY, "composition", "MISSING_RECORDING_SUBJECT", id="foreign-artist",
    ),
    pytest.param(
        ALBUM_RELEASE, "release", "composition", "«Группа крови» — альбом группы «Кино» 1988 года.", "album",
        "MUSIC_ENTITY_MISMATCH", id="archived_album_release_is_not_song_release",
    ),
    pytest.param(
        "Песня «Контур» вышла в 1988 году.", "release", "composition",
        "Альбом «Контур» вышел в 1988 году.", "album",
        "MISSING_MUSIC_SUBJECT_EVIDENCE", id="homonymous_album_cannot_prove_song_release",
    ),
    pytest.param(
        "Песня «Контур» вошла в одноимённый альбом.", "album_context", "album",
        "Песня «Контур» стала первым треком одноимённого альбома.", "composition",
        None, id="documented_track_album_relationship",
    ),
    pytest.param(
        "Песня «Контур» была написана в 1986 году.", "composition_creation", "composition", CHRONOLOGY, "composition",
        None, id="creation_date",
    ),
    pytest.param(
        "Песня «Контур» была написана в 1988 году.", "composition_creation", "composition", CHRONOLOGY, "composition",
        "MUSIC_MILESTONE_DATE_MISMATCH", id="release_date_cannot_replace_creation_date",
    ),
    pytest.param(
        "Сингл «Контур» вышел в 1988 году.", "release", "recording", CHRONOLOGY, "composition",
        None, id="release_remains_separate",
    ),
    pytest.param(PREMIERE, "composition_creation", "composition", PREMIERE, "composition",
                 "MUSIC_CATEGORY_MISMATCH", id="premiere_and_reaction_are_not_creation"),
    pytest.param(PREMIERE, "premiere", "composition", PREMIERE, "composition", None, id="supported_premiere"),
    pytest.param(
        "По воспоминаниям участников, вокалист сочинил инструментальные партии песни «Контур», а аранжировка менялась.",
        "composition_creation", "composition", ARRANGEMENT.replace("«Контура»", "песни «Контур»"), "composition",
        None, id="attributed_author_work_and_arrangement",
    ),
    pytest.param(
        "Для записи песни «Контур» бас и ударные записали одновременно.", "recording_process", "recording",
        RECORDING, "composition", None, id="specific_recording_process",
    ),
    pytest.param(
        "Идея названия песни «Контур» возникла из разговора с музыкантом.", "composition_creation", "composition",
        RECOLLECTION, "composition", "MUSIC_ATTRIBUTION_MISSING", id="source_speculation_is_not_author_intent",
    ),
    pytest.param(
        "Музыкант предположил, что разговор повлиял на выбор названия «Контур».", "composition_creation", "composition",
        RECOLLECTION, "composition", None, id="source_speculation_keeps_attribution",
    ),
    pytest.param(
        "Песня «Контур» вошла в хит-парад. Существует англоязычная версия песни, записанная во Франции и выпущенная в 2002 году.",
        "cultural_impact", "composition", "«Контур» вошёл в хит-парад, а его англоязычная версия вышла в 2002 году.",
        "composition", "MUSIC_CATEGORY_MISMATCH", id="live_chart_and_release_are_not_one_impact_claim",
    ),
    pytest.param(
        "Критик высоко оценил песню «Контур». Музыкант утверждал, что идею песни автору подсказал именно он.",
        "musical_features", "composition", RECOLLECTION, "composition", "MUSIC_CATEGORY_MISMATCH",
        id="live_reception_and_inspiration_are_not_musical_features",
    ),
    pytest.param(PREMIERE, None, None, PREMIERE, "composition", "MUSIC_CLASSIFICATION_MISSING", id="unclassified_live_claim"),
])
def test_music_publication_checks_category_subject_and_source(tmp_path, draft, category, entity, fragment, document_entity, reason):
    repo = CatalogRepository(str(tmp_path / "music.db"))
    title = "Группа крови" if draft == ALBUM_RELEASE else SONG
    repo.add_source(CatalogSource(source_id="source", title="Музыкальный архив", url="https://example.test/"))
    repo.add_evidence(Evidence(
        **ERA.model_dump(), role="musicologist", evidence_id="E1", source_id="source", fragment=fragment,
        music_entity=document_entity, music_recording_id="song",
    ))
    repo.add_recording(CatalogRecording(
        recording_id="song", title=title, artist="Трио", country_key=ERA.country_key,
        release_year=ERA.year, evidence_ids=["E1"],
    ))
    claim = Claim(
        claim_id="draft", role="musicologist", text=draft, recording_id="song",
        music_category=category, music_entity=entity, evidence_ids=["E1"],
    )
    model = FakeLLM([LLMReply(tool_call=ToolCall("submit_verdicts", {
        "verdicts": [{"id": 1, "verdict": "SUPPORTED"}],
    }))])
    verdict = FactChecker(repo, model, require_music_classification=True).check(ERA, claim)
    assert verdict.reason_code == reason
    assert verdict.verdict.status == ("insufficient" if reason else "supported")
    assert model.calls == (0 if reason else 1)
