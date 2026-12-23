"""Conservative bilingual checks for explicit chart positions in cited passages."""

import re
from dataclasses import dataclass

from backend.app.agents.contracts import Claim


# The market is intrinsic to these named charts, even when omitted in prose.
CHARTS = {
    "uk singles": ("GB", r"(?:uk|british|official) singles(?: chart)?|британск\w+ (?:синглов\w+ )?(?:чарт\w*|хит-парад\w*)"),
    "adult contemporary": ("US", r"(?:hot )?adult contemporary(?: chart)?"),
    "dance club": ("US", r"(?:hot )?dance club (?:songs|play)(?: chart)?"),
    "hot 100": ("US", r"(?:billboard )?hot 100"),
    "radio songs": ("US", r"radio songs"),
    "mainstream top 40": ("US", r"mainstream top 40"),
    "uk albums": ("GB", r"(?:uk|british) albums(?: chart)?"),
}
MARKETS = {
    "GB": r"uk|u\.k\.?|united kingdom|britain|british|великобритани\w*|британи\w*|британск\w*",
    "US": r"us|u\.s\.?(?:a\.?)?|united states|american|сша|американск\w*",
    "CA": r"canada|canadian|канад\w*",
    "AU": r"australia\w*|австрали\w*",
    "DE": r"germany|german|германи\w*|немецк\w*",
    "FR": r"france|french|франци\w*|французск\w*",
    "RU": r"russia\w*|росси\w*",
}
RANK_WORDS = (
    "one|first|перв\\w*|один", "two|second|втор\\w*|два", "three|third|трет\\w*|три",
    "four|fourth|четв[её]рт\\w*", "five|fifth|пят\\w*", "six|sixth|шест\\w*",
    "seven|seventh|седьм\\w*", "eight|eighth|восьм\\w*", "nine|ninth|девят\\w*",
    "ten|tenth|десят\\w*", "eleven|eleventh|одиннадцат\\w*", "twelve|twelfth|двенадцат\\w*",
    "thirteen|thirteenth|тринадцат\\w*", "fourteen|fourteenth|четырнадцат\\w*",
    "fifteen|fifteenth|пятнадцат\\w*", "sixteen|sixteenth|шестнадцат\\w*",
    "seventeen|seventeenth|семнадцат\\w*", "eighteen|eighteenth|восемнадцат\\w*",
    "nineteen|nineteenth|девятнадцат\\w*", "twenty|twentieth|двадцат\\w*",
)
RANK = re.compile(r"\b(?:[1-9]\d{0,2}(?:-?(?:го|е|й|м|я|ой|st|nd|rd|th))?|" + "|".join(RANK_WORDS) + r")\b", re.I)
PREFIX = re.compile(r"(?:#|№|no\.?|number|номером|peaked at|reached|ranked|hit|position|"
                    r"занял[аио]?|стал[аио]?|был[аио]?|достигл?[аио]?|до|[:—–-])\s*$", re.I)
SUFFIX = re.compile(r"^\s+(?:мест|позиц|строчк|по популярности|в чарт|на |place|position|on |in )", re.I)
CHART_LANGUAGE = re.compile(r"\b(?:chart|чарт|хит-парад|мест|позиц|строчк|rank|peaked|рейтинг|billboard|топ)", re.I)
YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
JOIN = re.compile(r"\s*(?:[,;]\s*(?:(?:в то время как|тогда как|а|и|while|and|but)\s+)?|"
                  r"\s+(?:и|and|but|while)\s+)", re.I)
SENTENCE = re.compile(r"(?<!\bNo\.)(?<!\b[A-Z]\.)(?<=[.!?])\s+|\n+", re.I)


@dataclass(frozen=True)
class Position:
    chart: str
    market: str
    rank: int
    years: frozenset[str]


def chart_name(text: str) -> tuple[str, str]:
    for name, (market, pattern) in CHARTS.items():
        if re.search(rf"\b(?:{pattern})\b", text, re.I):
            return name, market
    return "", ""


def market_name(text: str) -> str:
    return next((key for key, pattern in MARKETS.items() if re.search(rf"\b(?:{pattern})\b", text, re.I)), "")


def rank_values(text: str) -> list[int]:
    result = []
    if re.search(r"\b(?:topped|возглавил[аи]?)\b", text, re.I):
        result.append(1)
    for match in RANK.finditer(text):
        before, after = text[:match.start()], text[match.end():]
        if re.search(r"\b(?:hot|top|топ)\s*[-–]?\s*$", before, re.I):
            continue
        if not (PREFIX.search(before) or SUFFIX.match(after) or re.search(r"\bchart\s+$", before, re.I)):
            continue
        if re.match(r"\s*(?:weeks?|недел\w*|дн\w*|days?|%|лет\b)", after, re.I):
            continue
        value = match[0]
        if value[0].isdigit():
            result.append(int(re.match(r"\d+", value)[0]))
        else:
            result.append(next(i for i, pattern in enumerate(RANK_WORDS, 1) if re.fullmatch(pattern, value, re.I)))
    return result


def chart_clauses(text: str) -> list[str]:
    """Only split between positions, preserving introductory market and date clauses."""
    pieces = []
    start = 0
    for match in JOIN.finditer(text):
        left = text[start:match.start()]
        if rank_values(left) and rank_values(text[match.end():]):
            pieces.append(left.strip())
            start = match.end()
    pieces.append(text[start:].strip())
    return pieces


def positions(text: str) -> list[Position]:
    result = []
    for sentence in SENTENCE.split(text):
        if not (CHART_LANGUAGE.search(sentence) or chart_name(sentence)[0] or market_name(sentence)):
            continue
        market = ""
        years = frozenset()
        for part in chart_clauses(sentence):
            name, default = chart_name(part)
            market = market_name(part) or default or market
            years = frozenset(YEAR.findall(part)) or years
            ranks = rank_values(part)
            if len(ranks) == 1:
                result.append(Position(name, market, ranks[0], years))
    return result


def split_chart_claim(claim: Claim) -> list[Claim]:
    if claim.music_category != "popularity" or re.search(
        r"\b(?:не|никогда|если|одновременно|единственн\w*|по словам|возможно|якобы|по версии)\b", claim.text, re.I
    ):
        return [claim]
    parts = chart_clauses(claim.text)
    if YEAR.search(claim.text) and not all(YEAR.search(part) for part in parts):
        return [claim]
    if not 2 <= len(parts) <= 5 or len(SENTENCE.split(claim.text)) > 1:
        return [claim]
    result = []
    location = ""
    for index, part in enumerate(parts, 1):
        region = re.match(r"^В\s+(?:США|Великобритании|России|Канаде|Австралии|Германии|Франции)\b", part, re.I)
        if region:
            location = region[0]
        elif market_name(part):
            location = ""
        if index > 1:
            part = re.sub(r"\bона\b", "песня", part, flags=re.I)
            if re.match(r"^(?:перв|втор|трет|четв|пят|шест|седьм|восьм|девят|десят|\d)", part, re.I):
                part = "песня стала " + part
            elif re.match(r"^(?:заняла|достигла|стала|возглавила)\b", part, re.I):
                part = "песня " + part
            if location and not region:
                part = f"{location} {part}"
            if not re.search(r"\b(?:песня|композиция|трек|сингл)\b", part, re.I):
                return [claim]
        if len(positions(part)) != 1 or not (chart_name(part)[0] or market_name(part)):
            return [claim]
        result.append(claim.model_copy(update={
            "claim_id": f"{claim.claim_id}.chart{index}", "text": part[0].upper() + part[1:].rstrip(".") + ".",
        }))
    return result


def chart_issue(text: str, fragments: list[str], year: int | None):
    if not (CHART_LANGUAGE.search(text) or chart_name(text)[0]):
        return None
    targets = positions(text)
    if len(rank_values(text)) > len(targets):
        return "MISSING_CHART_EVIDENCE", "Не удалось однозначно связать каждое место с чартом."
    if not targets:
        return None
    actual = [position for fragment in fragments for position in positions(fragment)]
    for target in targets:
        matches = []
        for candidate in actual:
            if target.market and target.market != candidate.market:
                continue
            if target.chart and target.chart != candidate.chart:
                continue
            if not target.chart and not target.market and not candidate.chart and not candidate.market:
                # Anonymous rankings cannot establish an otherwise unscoped chart peak.
                continue
            if target.years and not target.years <= candidate.years:
                continue
            if not target.years and year and candidate.years and str(year) not in candidate.years:
                continue
            matches.append(candidate.rank)
        if target.rank not in matches:
            if matches:
                return "CHART_POSITION_MISMATCH", "Для указанного чарта и периода приведена другая позиция."
            return "MISSING_CHART_EVIDENCE", "Нет позиции для указанного чарта, страны и периода."
    return None
