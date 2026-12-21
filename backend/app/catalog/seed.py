from backend.app.agents.contracts import (
    EraRequest,
    Evidence,
)

from backend.app.catalog.repository import (
    CatalogRepository,
    CatalogRecording,
    CatalogSource,
)


# Начальные кандидаты и краткие пересказы источников.
# Материалы предназначены для последующего фактчекинга.

SEED_DATA = [
    (
        "kino-1982-sunny-days", "RU", 1982, "Кино", "Солнечные дни",
        [
            ("musicologist", "Банк России · Творчество Виктора Цоя",
             "https://cbr.ru/Content/Document/File/159602/coins_cbr_2023_pr.pdf#page=46",
             "В Ленинграде в 1981 году сложилась группа, позже названная «Кино». "
             "В 1982 году она выпустила первый альбом, «45»."),
            ("musicologist", "MusicBrainz · Первоначальный выпуск «45»",
             "https://musicbrainz.org/release/c591585d-5ece-4003-af50-6a26b898a831",
             "Последовательность дорожек первоначального выпуска «45» включает студийную запись «Солнечные дни» 1982 года."),
            ("historian", "Банк России · Творчество Виктора Цоя",
             "https://cbr.ru/Content/Document/File/159602/coins_cbr_2023_pr.pdf#page=46",
             "Летом 1981 года Виктор Цой выступил в ленинградском кафе «Трюм». "
             "В 1982 году группа «Кино» выпустила дебютный альбом «45»."),
        ],
    ),
    (
        "queen-1975",
        "ENGLAND",
        1975,
        "Queen",
        "Bohemian Rhapsody",
        [
            (
                "musicologist",
                "Queen — About the Band",
                "https://www.queenonline.com/queen",
                "Queen выпустили Bohemian Rhapsody в 1975 году. "
                "Композиция возглавляла британский чарт девять недель.",
            ),
            (
                "musicologist",
                "Queen — Live Archive",
                "https://www.queenonline.com/live/1970",
                "Ранние выступления Queen проходили в Англии, "
                "в том числе в Лондоне и Корнуолле.",
            ),
            (
                "historian",
                "UK Parliament — Election Statistics",
                "https://researchbriefings.files.parliament.uk/documents/CBP-7529/CBP-7529.pdf",
                "5 июня 1975 года в Великобритании состоялся "
                "референдум о членстве в Европейском сообществе. "
                "За сохранение членства проголосовали 67,2 процента.",
            ),
            (
                "cultural_expert",
                "British Film Institute — 10 great British films of 1975",
                "https://www.bfi.org.uk/lists/10-great-british-films-1975",
                "В британском кино в 1975 году вышел фильм Кена Расселла "
                "«Томми» (Tommy), экранизация рок-оперы группы The Who.",
            ),
            (
                "economist",
                "Office for National Statistics — RPI All Items: Percentage "
                "change over 12 months (CZBH)",
                "https://www.ons.gov.uk/economy/inflationandpriceindices/timeseries/czbh",
                "В Великобритании годовой рост индекса розничных цен "
                "(RPI, все категории) за 1975 год составил 24,2%.",
            ),
            (
                "political_scientist",
                "House of Commons Library — UK Election Statistics: 1918-2023, "
                "Table 31 (Referendum on membership of the European Community)",
                "https://researchbriefings.files.parliament.uk/documents/CBP-7529/CBP-7529.pdf#page=99",
                "На референдуме 5 июня 1975 года в Англии 68,7% голосов "
                "было подано за сохранение членства Великобритании "
                "в Европейском сообществе.",
            ),
        ],
    ),
    (
        "jackson-1982",
        "US",
        1982,
        "Michael Jackson",
        "Billie Jean",
        [
            (
                "musicologist",
                "Michael Jackson — Thriller",
                "https://www.michaeljackson.com/albums/thriller/",
                "Billie Jean входила в альбом Thriller, "
                "выпущенный в ноябре 1982 года.",
            ),
            (
                "musicologist",
                "Library of Congress — Recording Registry",
                "https://www.loc.gov/static/programs/national-recording-preservation-board/documents/birthplaces-and-origins-of-registry-talent.pdf",
                "Michael Jackson указан в реестре среди исполнителей, "
                "связанных со штатом Индиана, США.",
            ),
            (
                "historian",
                "NASA — STS-3",
                "https://www.nasa.gov/mission/sts-3/",
                "22 марта 1982 года стартовала третья испытательная "
                "миссия американского шаттла Columbia.",
            ),
        ],
    ),
    (
        "kino-1988",
        "RU",
        1988,
        "Кино",
        "Группа крови",
        [
            (
                "musicologist",
                "НАШЕ Радио — Группа крови",
                "https://www.nashe.ru/letopis/29",
                "Альбом группы Кино Группа крови датирован 1988 годом.",
            ),
            (
                "musicologist",
                "Maschina Records — Группа крови",
                "https://maschinarecords.com/product/mc-kino-gruppa-krovi-19882019-tape-edition",
                "В заголовке издатель указывает 1988 год, "
                "а в описании упоминает выпуск в 1987 году. "
                "Дата требует дополнительной проверки.",
            ),
            (
                "musicologist",
                "Культура.РФ — Виктор Цой",
                "https://www.culture.ru/events/1286867/viktor-coi",
                "История возникновения группы Кино связана "
                "с музыкальной сценой Ленинграда начала 1980-х.",
            ),
            (
                "historian",
                "United Nations — General Assembly",
                "https://digitallibrary.un.org/record/54974/files/A_43_PV.72-EN.pdf",
                "7 декабря 1988 года Михаил Горбачёв выступил "
                "на Генеральной Ассамблее ООН.",
            ),
        ],
    ),
    (
        "mumiy-1997",
        "RU",
        1997,
        "Мумий Тролль",
        "Владивосток 2000",
        [
            (
                "musicologist",
                "Мумий Тролль — Морская",
                "https://mumiytroll.com/music/0/album/21",
                "Композиция Владивосток 2000 входит в альбом Морская, "
                "выпущенный 24 апреля 1997 года.",
            ),
            (
                "musicologist",
                "Мумий Тролль — О группе",
                "https://mumiytroll.com/about",
                "Группа Мумий Тролль была создана во Владивостоке.",
            ),
            (
                "historian",
                "NATO — Founding Act",
                "https://www.nato.int/en/about-us/official-texts-and-resources/official-texts/1997/05/27/founding-act",
                "27 мая 1997 года в Париже был подписан "
                "Основополагающий акт Россия — НАТО.",
            ),
        ],
    ),
]


APPROVED_PLAYBACK = {
    "kino-1982-sunny-days": [{
        "provider": "youtube",
        "embed_url": "https://www.youtube.com/embed/n4VNL7W1Ib4",
        "source_url": "https://www.youtube.com/watch?v=n4VNL7W1Ib4",
        "verification": "playback_verified",
        "checked_on": "2026-12-21",
        "checked_region": "test network (region unreported)",
    }],
    "mumiy-1997": [{
        "provider": "bandcamp",
        "embed_url": "https://bandcamp.com/EmbeddedPlayer/v=2/track=322020925/size=large/tracklist=false/artwork=small/",
        "source_url": "https://mumiytroll.bandcamp.com/track/2000",
        "verification": "playback_verified",
        "checked_on": "2026-12-21",
        "checked_region": "test network (region unreported)",
    }, {
        "provider": "rutube",
        "embed_url": "https://rutube.ru/play/embed/854bffd82b1d642dc85da5fb1a88a2f2/",
        "source_url": "https://rutube.ru/video/854bffd82b1d642dc85da5fb1a88a2f2/",
        "verification": "embed_confirmed",
        "checked_on": "2026-12-21",
        "checked_region": "test network (region unreported)",
    }],
}


def seed_catalog(
    repository: CatalogRepository, entries=SEED_DATA, approved=APPROVED_PLAYBACK, provenance=None, *,
    refresh_playback=False,
):
    """Добавляет стартовые данные без создания дубликатов."""

    bundle = []
    for recording_id, country, year, artist, title, materials in entries:
        evidence_ids = []
        validated_materials = []

        for index, material in enumerate(materials, start=1):
            role, source_title, url, fragment, *classification = material

            source_id = f"{recording_id}-S{index}"
            evidence_id = f"{recording_id}-E{index}"

            source = CatalogSource(
                source_id=source_id,
                title=source_title,
                url=url,
            )

            evidence = Evidence(
                evidence_id=evidence_id,
                source_id=source_id,
                country_key=country,
                year=year,
                role=role,
                fragment=fragment,
                music_entity=classification[0] if classification else None,
                music_recording_id=recording_id if classification else None,
            )

            validated_materials.append((source, evidence))

            if role == "musicologist":
                evidence_ids.append(evidence_id)

        recording = CatalogRecording(
            recording_id=recording_id,
            title=title,
            artist=artist,
            country_key=country,
            release_year=year,
            evidence_ids=evidence_ids,
            approved_playback=approved.get(recording_id),
            provenance=(provenance or {}).get(recording_id),
        )
        bundle.append((recording, validated_materials))

    repository.seed_recordings(bundle, refresh_playback=refresh_playback)
    return len(entries)


if __name__ == "__main__":
    repository = CatalogRepository()
    count = seed_catalog(repository)

    print("Seed catalog: SUCCESS")
    print("Recordings:", count)

    for _, country, year, _, _, _ in SEED_DATA:
        request = EraRequest(
            country_key=country,
            year=year,
        )

        for recording in repository.find_recordings(request):
            print(
                country,
                year,
                recording.artist,
                "-",
                recording.title,
            )
