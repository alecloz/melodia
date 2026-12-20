"""Narrow consistency checks for explicit relations in an otherwise semantic verdict."""

import re
import unicodedata
from decimal import Decimal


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

EXACT_RATE = re.compile(
    r"\b(?P<metric>unemployment(?:\s+rate)?|inflation(?:\s+rate)?|"
    r"(?:уровень\s+)?безработиц[аы]|(?:уровень\s+)?инфляци[яи])"
    r"\s+(?:was|hit|stood\s+at|reached|составил[аи]?|составлял[аи]?|достиг(?:ла)?)"
    r"\s+(?P<value>\d+(?:[.,]\d+)?)\s*(?:%|percent\b|процент(?:а|ов)?\b)"
)
MAJORITY_CLAUSES = re.compile(r"[.!?;,:\n]+")
TIME_CLAUSES = re.compile(r"[.!?;\n]+")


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
        metric = match["metric"]
        key = "unemployment" if "unemployment" in metric or "безработиц" in metric else "inflation"
        rates.setdefault(key, set()).add(Decimal(match["value"].replace(",", ".")))
    return rates


def unsupported_relation(claim: str, fragments: list[str]) -> tuple[str, str] | None:
    """Return a reason only for a recognized mismatch, never a positive verdict."""
    claim = unicodedata.normalize("NFKC", claim).casefold()
    evidence = [unicodedata.normalize("NFKC", fragment).casefold() for fragment in fragments]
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
    return None
