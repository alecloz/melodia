"""Estimate breadth of retrieved facts. This does not verify claims."""

import re

from backend.app.agents.evidence_quality import incomplete_line
from backend.app.catalog.research_sources import publisher_id


# Topic stems and the two localized search refinements.
DIRECTIONS = {
    "historian": {
        "events": ("конференц|съезд|авари|катастроф|событи|disaster|conference|congress|event", "главные события", "major events"),
        "society": ("протест|обществен|демонстрац|реформ|protest|social|reform", "общественные изменения", "social changes"),
        "everyday": ("повседнев|быт|населени|семь|household|daily life", "повседневная жизнь", "daily life"),
        "science": ("наук|технолог|научн|косм|изобрет|science|technolog|space", "наука техника", "science technology"),
    },
    "cultural_expert": {
        "screen": ("кино|фильм|телевид|прокат|картин|cinema|film|television|box office", "кино телевидение", "cinema television"),
        "arts": ("литератур|театр|искусств|книг|роман|theat|literat|novel|art", "литература искусство", "literature arts"),
        "youth": ("молод[её]ж|субкультур|массовая культура|youth|pop culture", "молодёжная культура", "youth culture"),
        "leisure": ("досуг|выстав|фестивал|концерт|festival|concert|leisure|exhibit", "досуг фестивали", "leisure festivals"),
    },
    "economist": {
        "growth": ("реформ|ввп|внп|производств|экономическ|reform|gdp|recession|growth", "экономические реформы ВВП", "economic reforms GDP"),
        "income": ("зарплат|заработн|доход|wage|income|salar", "доходы зарплаты", "income wages"),
        "prices": ("цен|инфляц|потреблен|price|inflation|consumption", "цены потребление", "prices consumption"),
        "living": ("уровень жизни|бедност|жиль|дефицит|living standard|poverty|housing", "уровень жизни", "living standards"),
    },
    "political_scientist": {
        "reforms": ("реформ|выбор|избирательн|reform|election", "внутренние реформы", "domestic reforms"),
        "decisions": ("закон|указ|постановлен|декларац|law|act\\b|legislat|decree", "государственные решения законы", "legislation decisions"),
        "international": ("международные отношения|внешняя политика|границ|вывод войск|foreign policy|international relations|withdrawal", "международные отношения", "foreign relations"),
        "diplomacy": ("дипломат|договор|соглашен|переговор|summit|diploma|treaty|agreement", "дипломатия переговоры", "diplomacy treaties"),
    },
    "musicologist": {
        "creation": ("придум|сочин|замыс|вдохнов|напис|создава|inspir|wrote|composed", "история создания интервью", "writing inspiration interview"),
        "authorship": ("автор|композитор|написал|songwrit|written by|wrote|composer", "автор песни", "songwriter"),
        "recording": ("запис|студи|аранжир|партии|соло|record|studio|arrang", "аранжировка студийная запись", "studio recording"),
        "release": ("выпущ|выпуск|релиз|вышл|издан|release|issued", "выпуск релиз", "release"),
        "impact": ("хит|чарт|критик|популяр|ротаци|hit|chart|critic|popular", "популярность рецензии", "charts reviews"),
    },
}

FACT = re.compile(
    r"\b(?:[а-яё]{2,}(?:[аиыео]л[аио]?|лись|лась|лось|лся|ены|ена|ено|ан[аыо]?|ят[аыо]?|ется|ён)|"
    r"вырос\w*|прин[её]с\w*|вышл\w*|was|were|had|saw|rose|fell|grew|wrote|became|made|"
    r"(?!united\b)[a-z]{3,}ed)\b|"
    r"\d\s*(?:%|млн|миллион|руб|процент|percent|million)", re.I,
)


def assess(role, selected):
    topics = DIRECTIONS[role]
    covered = set()
    publishers = set()
    facts = set()
    for source, fragment, _ in selected:
        for line in fragment.splitlines():
            line = re.sub(r"\[Вопрос .*?\] Ответ: ", "", line)
            if incomplete_line(line) or line.endswith("?") or len(line.split()) < 4:
                continue
            if not (FACT.search(line) or (" · " in line and ":" in line)):
                continue
            matched = {key for key, (terms, _, _) in topics.items() if re.search(r"\b(?:" + terms + ")", line, re.I)}
            if matched:
                covered.update(matched)
                facts.add(line.casefold())
                publishers.add(publisher_id(source.url))
    sufficient = len(publishers) >= 2 and len(facts) >= 2 and len(covered) >= 2
    if role == "musicologist":
        sufficient = sufficient and "creation" in covered and len(covered) >= 3
    return sufficient, covered, [topic for topic in topics if topic not in covered]
