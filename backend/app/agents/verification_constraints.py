"""Narrow consistency checks for explicit relations in an otherwise semantic verdict."""

import re
import unicodedata
from decimal import Decimal

from backend.app.agents.evidence_quality import passage_issue


YEAR = r"[12]\d{3}"
YEAR_RANGE = re.compile(rf"\b({YEAR})(?:\s*[-–—−]\s*|\s+(?:по|до|to|through)\s+)({YEAR})\b")
OPEN_START = re.compile(rf"\b(?:начиная\s+с|с|since|starting\s+in)\s+({YEAR})\b")
RECURRING = re.compile(r"\b(?:every\s+year|annually|each\s+year|ежегодно|каждый\s+год)\b")
SUBPERIOD = re.compile(r"\b(?:в\s+период|на\s+отрезке|during|in\s+the\s+period)\s+(?:с\s+|from\s+)?$")
FOLLOWING_EXCEPTION = re.compile(
    rf"^\s*(?:год(?:а|у|ах|ы|ов)?\b\s*|гг?\.\s*)?[,;(\s]*"
    rf"(?:за\s+исключением|кроме|except(?:\s+for)?|excluding|with\s+the\s+exception\s+of)"
    rf"\s+(?:в\s+)?({YEAR})\b"
)

CHAMBER = r"(?:chambers?|houses?|палат(?:е|ы|а|ах|ами|ой|у)?)"
BOTH_CHAMBERS = re.compile(
    rf"\b(?:both(?:\s+of\s+the\s+two)?|each\s+of\s+the\s+two|"
    rf"обеих|обеими|обе|кажд(?:ой|ую)\s+из\s+двух|(?<!из\s)двух|двумя)\s+{CHAMBER}\b"
)
ONE_CHAMBER = re.compile(
    rf"\b(?:(?:either|one\s+of\s+the|one)\s+(?:of\s+the\s+)?(?:two\s+)?|"
    rf"(?:одн(?:ой|у|а)\s+из|любой\s+из)\s+(?:двух\s+)?){CHAMBER}\b"
)
MAJORITY = re.compile(r"\b(?:majorit\w*|большинств\w*)\b")
PARTY = re.compile(r"\b(?:republican\w*|республикан\w*|democrat\w*|демократ\w*)\b")

RATE_METRIC = (
    r"unemployment(?:\s+rate)?|inflation(?:\s+rate)?|"
    r"(?:уровень\s+)?безработиц[аы]|(?:уровень\s+)?инфляци[яи]"
)
RATE_VERB = r"was|hit|stood\s+at|reached|составил[аи]?|составлял[аи]?|достиг(?:ла)?"
PERCENT = r"(?P<value>\d+(?:[.,]\d+)?)\s*(?:%|percent\b|процент(?:а|ов)?\b)"
EXACT_RATE = re.compile(rf"\b(?P<metric>{RATE_METRIC})\s+(?:{RATE_VERB})\s+{PERCENT}")

MONTH_NAMES = (
    ("january", "январ[ея]"), ("february", "феврал[ея]"), ("march", "март[еа]"),
    ("april", "апрел[ея]"), ("may", "ма[ея]"), ("june", "июн[ея]"),
    ("july", "июл[ея]"), ("august", "август[еа]"), ("september", "сентябр[ея]"),
    ("october", "октябр[ея]"), ("november", "ноябр[ея]"), ("december", "декабр[ея]"),
)
PERIOD_PATTERN = re.compile(
    r"\b(?:in|в)\s+(?:"
    + "|".join(f"(?P<{english}>{english}|{russian})" for english, russian in MONTH_NAMES)
    + rf")(?:\s+(?P<year>{YEAR})(?:\s+года?)?)?\b"
    + rf"|\b(?P<year_end>(?:by|at)\s+the\s+end\s+of\s+|(?:к\s+концу|в\s+конце)\s+)"
      rf"(?:(?P<end_year>{YEAR})(?:\s+года?)?|the\s+year|года)\b"
)
SENTENCES = re.compile(r"(?<=[.!?;])\s+|\n+")
COORDINATED_PREDICATES = re.compile(r",?\s+(?:and|but|а|но)\s+")
RATE_SUBJECT = re.compile(rf"^(?P<metric>{RATE_METRIC})\b")
RATE_VALUE = re.compile(
    rf"^(?:{RATE_VERB}|peaked\s+at)\s+"
    rf"(?:(?:a|an)\s+(?:\w+\s+){{0,3}}(?:high|low|level|record)\s+of\s+)?{PERCENT}"
)
GEOGRAPHIC_QUALIFIER = re.compile(
    rf"^(?:in|в)\s+(?P<place>[\w-]+(?:\s+[\w-]+){{0,3}})\s+(?=(?:{RATE_VERB})\b)"
)
CAUSAL_RELATION = re.compile(
    r"\b(?:потому\s+что|из-за|вследствие|благодаря|в\s+результате|"
    r"следствием|причиной|прив[её]л[аои]?\s+к|вызва(?:л[аои]?|н[аоы]?)|"
    r"because(?:\s+of)?|due\s+to|as\s+a\s+result\s+of|resulted\s+(?:in|from)|"
    r"caused(?:\s+by)?|led\s+to|driven\s+by)\b"
)
MEASUREMENT_TERM = re.compile(
    r"\b(?:индекс\w*|показател\w*|уров\w*|дол[яиюе]|цен\w*|"
    r"rate|index|share|ratio|prices?)\b"
)
PERCENT_MEASUREMENT = re.compile(
    rf"[\w\s’'–-]+(?:\([^()\n]+\)[\w\s’'–-]*)?"
    rf"\s+(?:{RATE_VERB}|peaked\s+at|grew\s+by|вырос[аои]?\s+на)\s+{PERCENT}"
    r"(?:\s+(?:in|for|в|за)\s+[\w\s-]+)?[.!]?"
)
MAJORITY_CLAUSES = re.compile(r"[.!?;,:\n]+")
TIME_CLAUSES = re.compile(r"[.!?;\n]+")
ENACTMENT_MONTH = re.compile(
    rf"(?:^|[.!?;\n]\s*)(?:в\s+|\d{{1,2}}\s+)?"
    rf"(?P<month>январ|феврал|март|апрел|ма|июн|июл|август|сентябр|октябр|ноябр|декабр)[аеюяй]?\s+"
    rf"(?P<year>{YEAR})(?:\s+года)?\s+"
    r"(?:после\s+[\w\s]{1,60}\s+)?(?:был\s+)?принят\s+(?:новый\s+)?"
    r"закон\s+(?:ссср\s+)?[«“\"](?P<title>[^»”\"\n]+)[»”\"]"
)
TEST_FLIGHT_ORDINAL = re.compile(
    r"\b(?P<ordinal>перв\w*|втор\w*|трет\w*|четв[её]рт\w*)\s+"
    r"испытательн\w*\s+(?:пол[её]т\w*|мисси\w*)\b"
)


def _test_flight_ordinals(text: str) -> set[str]:
    return {match["ordinal"][:4] for match in TEST_FLIGHT_ORDINAL.finditer(text)}


def _enactment_months(text: str) -> dict[tuple[str, str], set[str]]:
    months: dict[tuple[str, str], set[str]] = {}
    for match in ENACTMENT_MONTH.finditer(text):
        key = (" ".join(match["title"].split()), match["year"])
        months.setdefault(key, set()).add(match["month"])
    return months


def _majority_scopes(text: str):
    for clause in MAJORITY_CLAUSES.split(text):
        majority = MAJORITY.search(clause)
        if not majority:
            continue
        party = list(PARTY.finditer(clause, 0, majority.start()))
        subject = party[-1][0] if party else ""
        actor = (
            "republican" if subject.startswith(("republican", "республикан")) else
            "democrat" if subject else None
        )
        if BOTH_CHAMBERS.search(clause):
            yield actor, "both"
        elif ONE_CHAMBER.search(clause):
            yield actor, "one"


def _rates(text: str) -> dict[str, set[Decimal]]:
    rates: dict[str, set[Decimal]] = {}
    for match in EXACT_RATE.finditer(text):
        rates.setdefault(_rate_metric(match["metric"]), set()).add(Decimal(match["value"].replace(",", ".")))
    return rates


def _rate_metric(metric: str) -> str:
    return "unemployment" if "unemployment" in metric or "безработиц" in metric else "inflation"


def _dated_rates(text: str):
    """Bind the percent to the period of its own predicate, including shared subjects."""
    for sentence in SENTENCES.split(text):
        metric = place = preceding_year = None
        for clause in COORDINATED_PREDICATES.split(sentence):
            clause = clause.strip()
            periods = list(PERIOD_PATTERN.finditer(clause))
            period = periods[0] if len(periods) == 1 else None
            if period and not period.start():
                clause = clause[period.end():].lstrip(" ,")

            subject = RATE_SUBJECT.match(clause)
            if subject:
                metric = _rate_metric(subject["metric"])
                clause = clause[subject.end():].lstrip()
                inline_period = PERIOD_PATTERN.match(clause)
                if inline_period:
                    clause = clause[inline_period.end():].lstrip(" ,")
                qualifier = GEOGRAPHIC_QUALIFIER.match(clause)
                place = qualifier["place"] if qualifier else None
                if qualifier:
                    clause = clause[qualifier.end():]

            value = RATE_VALUE.match(clause)
            if not subject and not value:
                metric = place = preceding_year = None
            if not period or not metric:
                continue
            year = period["year"] or period["end_year"]
            if value:
                name = "year_end" if period["year_end"] else next(
                    english for english, _ in MONTH_NAMES if period[english]
                )
                yield metric, place, Decimal(value["value"].replace(",", ".")), name, year or preceding_year
            if year:
                preceding_year = year


def _has_mismatched_rate_period(claim: str, fragments: list[str]) -> bool:
    cited = [item for fragment in fragments for item in _dated_rates(fragment)]
    for metric, place, value, period, year in _dated_rates(claim):
        comparable = [
            (source_period, source_year)
            for source_metric, source_place, source_value, source_period, source_year in cited
            if source_metric == metric and source_value == value
            and (not place or not source_place or place == source_place)
        ]
        if comparable and not any(
            period == source_period and (not year or not source_year or year == source_year)
            for source_period, source_year in comparable
        ):
            return True
    return False


def _only_percentage_measurements(fragments: list[str]) -> bool:
    sentences = [sentence.strip() for fragment in fragments for sentence in SENTENCES.split(fragment) if sentence.strip()]
    return bool(sentences) and all(
        MEASUREMENT_TERM.search(sentence) and not CAUSAL_RELATION.search(sentence)
        and PERCENT_MEASUREMENT.fullmatch(sentence)
        for sentence in sentences
    )


TREATY_ROLES = {
    "party": r"сторон(?:а|ами|ы|ой) (?:соглашени\w*|договор\w*)|part(?:y|ies) to the (?:agreement|treaty)",
    "guarantor": r"гарант(?:ами|ом|ы)?\b|guarantors?\b",
    "mediator": r"посредник(?:ами|ом|и)?\b|mediators?\b",
    "observer": r"наблюдател(?:ями|ем|и|ь)\b|observers?\b",
}
ACTOR = r"(?:[A-ZА-ЯЁ]{2,}|[A-ZА-ЯЁ][а-яёa-z-]+)(?: (?:и|and) (?:[A-ZА-ЯЁ]{2,}|[A-ZА-ЯЁ][а-яёa-z-]+))?"
ROLE_LINK = r"(?i:\s+(?:(?:были|был[ао]?|стали|выступили|выступали|выступил[аи]?|являлись|является|were|was|acted as|—|–)\s+)?(?:в качестве )?)"
ROLE_PATTERNS = [
    (role, re.compile(pattern))
    for role, label in TREATY_ROLES.items()
    for pattern in (
        rf"\b(?P<actor>{ACTOR}){ROLE_LINK}(?i:{label})",
        rf"(?i:\b(?:{label})){ROLE_LINK}(?P<actor>{ACTOR})\b",
    )
]


def participant_roles(text: str) -> dict[str, set[str]]:
    roles = {}
    for role, pattern in ROLE_PATTERNS:
        for match in pattern.finditer(text):
            for actor in re.split(" и | and ", match["actor"]):
                roles.setdefault(actor, set()).add(role)
    return roles


MONEY = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(рубл\w*|доллар\w*|фунт\w*|dollars?|pounds?|roubles?|rubles?|usd|gbp|rub)\b")


def currencies(text: str) -> dict[Decimal, set[str]]:
    values = {}
    for amount, unit in MONEY.findall(text):
        if unit.startswith(("руб", "rub", "roub")):
            currency = "RUB"
        elif unit.startswith(("фунт", "pound", "gbp")):
            currency = "GBP"
        else:
            currency = "USD"
        values.setdefault(Decimal(amount.replace(",", ".")), set()).add(currency)
    return values


STRONG_QUALIFIERS = (
    (r"единственн\w*|only time|sole", r"единственн\w*|лишь раз|only (?:time|occasion|one|instance)|sole|just once"),
    (r"одновременно|simultaneously", r"одновременн\w*|в одно и то же время|simultaneous\w*|concurrently|at the same time|same week"),
    (r"впервые|for the first time", r"впервые|перв\w*|дебют\w*|first|debut\w*|premiere\w*"),
    (r"последн\w*|last ever", r"последн\w*|финальн\w*|last|final|closing"),
    (r"крупнейш\w*|largest", r"крупнейш\w*|крупнее всех|largest|biggest|greatest"),
    (r"сам\w+ популярн\w*|most popular", r"сам\w+ популярн\w*|most popular|наиболее популярн\w*"),
    (r"никогда|never", r"никогда|ни разу|never|not once"),
    (r"исключительно|exclusively", r"исключительно|только|exclusively|solely|only"),
)


def unsupported_relation(claim: str, fragments: list[str]) -> tuple[str, str] | None:
    """Return a reason only for a recognized mismatch, never a positive verdict."""
    if issue := passage_issue(claim, fragments):
        return issue
    roles = participant_roles("\n".join(fragments))
    for actor, stated in participant_roles(claim).items():
        if actor in roles and stated.isdisjoint(roles[actor]):
            return "PARTICIPANT_ROLE_MISMATCH", "Свидетельство указывает другую роль участника."
    claim = unicodedata.normalize("NFKC", claim).casefold()
    evidence = [unicodedata.normalize("NFKC", fragment).casefold() for fragment in fragments]
    units = currencies("\n".join(evidence))
    for amount, stated in currencies(claim).items():
        if amount not in units and units:
            return "MISSING_AMOUNT", "Указанная денежная сумма отсутствует в свидетельстве."
        if amount in units and stated.isdisjoint(units[amount]):
            return "CURRENCY_MISMATCH", "Сумма в свидетельстве выражена в другой валюте."
    evidence_ranges = {match.groups() for part in evidence for match in YEAR_RANGE.finditer(part)}
    open_years = {
        match[1]
        for fragment in evidence for clause in TIME_CLAUSES.split(fragment)
        if RECURRING.search(clause)
        for match in OPEN_START.finditer(clause)
    }

    for period in YEAR_RANGE.finditer(claim):
        start, end = period.groups()
        exception = FOLLOWING_EXCEPTION.match(claim[period.end():])
        if int(start) > int(end) or (exception and not int(start) <= int(exception[1]) <= int(end)):
            return "INCONSISTENT_DATE_RANGE", "Границы периода и указанное исключение несовместимы."
        if start in open_years and (start, end) not in evidence_ranges and not SUBPERIOD.search(claim[:period.start()]):
            return "UNSUPPORTED_PERIOD_END", "Открытый период в источнике не подтверждает названный год окончания."

    enacted = _enactment_months("\n".join(evidence))
    for law, stated in _enactment_months(claim).items():
        supplied = enacted.get(law, set())
        if len(stated) == len(supplied) == 1 and stated != supplied:
            return "UNSUPPORTED_ENACTMENT_MONTH", "Месяц принятия названного закона отличается от месяца в свидетельстве."

    stated_ordinals = _test_flight_ordinals(claim)
    cited_ordinals = _test_flight_ordinals("\n".join(evidence))
    if len(stated_ordinals) == len(cited_ordinals) == 1 and stated_ordinals != cited_ordinals:
        return "UNSUPPORTED_FLIGHT_ORDINAL", "Порядковый номер испытательного полёта отличается от указанного в источнике."

    cited_majorities = [item for fragment in evidence for item in _majority_scopes(fragment)]
    for actor, scope in _majority_scopes(claim):
        if scope != "both":
            continue
        relevant = {size for party, size in cited_majorities if actor is None or party in {actor, None}}
        if relevant == {"one"}:
            return "UNSUPPORTED_QUANTIFIER", "Свидетельство об одной из палат не подтверждает большинство в обеих."

    claim_rates = _rates(claim)
    evidence_rates = _rates("\n".join(evidence))
    for metric, stated in claim_rates.items():
        supplied = evidence_rates.get(metric, set())
        if len(stated) == len(supplied) == 1 and stated != supplied:
            return "UNSUPPORTED_EXACT_RATE", "Точное значение показателя отличается от значения в свидетельстве."
    if _has_mismatched_rate_period(claim, evidence):
        return "UNSUPPORTED_RATE_PERIOD", "Свидетельство относит указанное значение показателя к другому периоду."
    if CAUSAL_RELATION.search(claim) and _only_percentage_measurements(evidence):
        return "MISSING_CAUSAL_EVIDENCE", "Приведённые измерения не подтверждают заявленную причинную связь."
    passages = [line for part in evidence for line in SENTENCES.split(part)]
    required = [pattern for marker, pattern in STRONG_QUALIFIERS if re.search(rf"\b(?:{marker})\b", claim)]
    if required and not any(all(re.search(rf"\b(?:{pattern})\b", line) for pattern in required) for line in passages):
        return "UNSUPPORTED_QUANTIFIER", "Нет прямого подтверждения заявленного ограничения или сравнения."
    if CAUSAL_RELATION.search(claim):
        causes = [line for line in passages if CAUSAL_RELATION.search(line) or re.search(
            r"\b(?:prompted|triggered|resulting in|causing|forced|encouraged|повлек\w*|прин[её]с\w* известность)\b", line
        )]
        for relation in (r"\b(?:фильм|кино|movie|film)", r"\b(?:известн|популярн|слав|хит|fame|popular|famous)"):
            if re.search(relation, claim):
                causes = [line for line in causes if re.search(relation, line)]
        if not causes:
            return "MISSING_CAUSAL_EVIDENCE", "В свидетельствах отсутствует указанная причинная связь."
    subperiod_ends = {period[2] for period in YEAR_RANGE.finditer(claim)
                      if period[1] in open_years and SUBPERIOD.search(claim[:period.start()])}
    for stated_year in re.findall(r"\b(?:18|19|20)\d{2}\b(?=\s*(?:год\w*|г\.|year))", claim):
        if stated_year in subperiod_ends:
            continue
        if not any(re.search(rf"\b{stated_year}\b", part) for part in evidence):
            return "MISSING_EVENT_YEAR", "Год события отсутствует в приведённом свидетельстве."
    for value in re.finditer(PERCENT, claim):
        number = Decimal(value["value"].replace(",", "."))
        approximate = re.search(r"\b(?:около|примерно|about|approximately)\s+$", claim[:value.start()])
        supplied = [Decimal(item["value"].replace(",", "."))
                    for part in evidence for item in re.finditer(PERCENT, part)]
        if number not in supplied and not (approximate and any(round(rate, -number.as_tuple().exponent) == number
                                                                for rate in supplied)):
            return "UNSUPPORTED_EXACT_RATE", "Нет подтверждения указанного процентного значения."
    return None


ALBUM_PLACEMENT = re.compile(
    r"""^\s*(?:(?:песня|композиция|трек|the song|the track)\s+)?"""
    r"""[«“"](?P<song>[^»”"]+)[»”"]\s+"""
    r"""(?:вошл[ао]|вышл[ао]|(?:был[аио]?\s+)?включ[её]н[ао]?|was included|appeared)\s+"""
    r"""(?:в\s+(?P<early>\d{4})\s+году\s+)?"""
    r"""(?:в|на|in|on)\s+(?:(?:студийный|студийном|the|studio)\s+)*(?:альбоме?|album)\s+"""
    r"""[«“"](?P<album>[^»”"]+)[»”"]"""
    r"""(?:,?\s+(?:(?:выпущенн\w*|опубликованн\w*)\s+в\s+|released in\s+|в\s+)?(?P<year>\d{4})(?:\s+год\w*)?)?[.!]?\s*$""",
    re.IGNORECASE,
)


def finding_key(text: str, recording_id: str | None, music_category: str | None) -> tuple:
    """Unify only equivalent album placement, without dropping added facts or qualifiers."""
    def normalized(value: str) -> str:
        folded = unicodedata.normalize("NFC", value.casefold()).replace("ё", "е")
        return " ".join(re.findall(r"\w+|(?<=\d)[.,/–-](?=\d)|%", folded))

    if recording_id and music_category in {"release", "album_context"} and (match := ALBUM_PLACEMENT.fullmatch(text)):
        if not (match["early"] and match["year"]):
            return (recording_id, "album_placement", normalized(match["song"]), normalized(match["album"]),
                    match["year"] or match["early"])
    return (recording_id, "text", normalized(text))
