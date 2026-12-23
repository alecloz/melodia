"""Evidence defects shared by retrieval and verification, including legacy passages."""

import re


BIBLIOGRAPHY = re.compile(
    r"(?:^|\s)(?:\d+[.)]\s*)?(?:см\.\s+(?:доклад|также)|"
    r"[а-яёa-z-]+\s+[а-яёa-z]\.\s*[а-яёa-z]\.\s+[^.\n]{3,180}\.\s*[—–-]\s*(?:м|спб|л)\.|"
    r"[^.\n]{3,180}\.\s*[—–-]\s*(?:м|спб|л)\.[,:]\s*(?:[а-яё]+,\s*)?\d{4})", re.I,
)
INCOMPLETE = re.compile(r"\b(?:в|за|к|на|по|от|и|или|составил[аио]?|в\s+\d{4}\s+году|in\s+\d{4})$", re.I)


def incomplete_line(line: str) -> bool:
    return bool(BIBLIOGRAPHY.search(line) or INCOMPLETE.search(line.rstrip()))


DEPENDENT = re.compile(
    r"^(?:в \d{4} году\s+)?(?:(?:также|затем|позже|впоследствии|и)\s+)?(?:она?|оно|они|его|е[её]|их|оба|обе|"
    r"этот|эта|эти|тогда|там|это)\b|\b(?:того же года|в том же году|в этом году|в следующем году)\b", re.I,
)


def event_issue(claim, lines):
    if DEPENDENT.search(claim):
        return "DEPENDENT_CLAIM", "Не указан самостоятельный субъект или период."
    fame = r"\b(?:известн\w*|популярн\w*|хит\w*|славу)\b"
    if (re.search(r"\b(?:одн\w+ из самых|стал\w*|получил\w*)\b", claim, re.I)
            and re.search(fame, claim, re.I) and "по популярности на " not in claim.casefold()):
        required = [fame] + [term for term in ("из самых", "после выхода") if term in claim.casefold()]
        if not any(all(re.search(term, line, re.I) for term in required) for line in lines):
            return "MISSING_RECOGNITION", "Нет подтверждения степени или времени известности."
    landing = r"\b(?:приземл\w*|вернул\w*|возвращ\w*|совершил\w* посадку)\b"
    decision = r"\b(?:приня\w*|принима\w*|утверд\w*|изда\w*)\b"
    returning = bool(re.search(landing, claim, re.I))
    if not returning and not (re.search(r"\b(?:постановлени|указ|закон)", claim, re.I) and re.search(decision, claim, re.I)):
        return None
    subjects = re.findall(r'«([^»]+)»', claim) if returning else []
    dates = re.findall(r"\b(?:(\d{1,2})\s+)?(январ|феврал|март|апрел|ма[ейя]|июн|июл|август|сентябр|октябр|ноябр|декабр)[аеюя]?\b",
                       claim.casefold())
    for subject in subjects or [""]:
        matches = []
        for line in lines:
            for part in re.split(r"[;\n]|(?<=[.!?])\s+", line.casefold()):
                if subject.casefold() not in part:
                    continue
                if verb := re.search(landing if returning else decision, part):
                    if returning and re.search(r"запуск|старт", part[:verb.start()]):
                        part = part[verb.start():]
                    if not returning:
                        part = re.sub("«[^»]+»", "", part)
                    matches.append(part)
        patterns = [r"\b" + (day + r"\s+" if day else "") + ("ма[ейя]" if month in ("мая","май","мае") else month)
                    for day, month in dates]
        if not returning and dates:
            patterns.extend(r"\b" + year + r"\b" for year in re.findall(r"\b(\d{4})\s+год[ау]\b", claim))
        if not any(all(re.search(pattern, part) for pattern in patterns) for part in matches):
            return "EVENT_DATE_MISMATCH", "Событие и его дата не подтверждены вместе."
    return None


def passage_issue(claim: str, passages: list[str]) -> tuple[str, str] | None:
    lines = [line.strip() for text in passages for line in text.splitlines() if line.strip()]
    usable = [line for line in lines if not incomplete_line(line)]
    if not usable:
        return "NO_SUBSTANTIVE_EVIDENCE", "Ссылка на публикацию или обрывок текста не подтверждает тезис."
    if issue := event_issue(claim, usable):
        return issue
    # Keep audience quantities attached to the named film in a structured table.
    film = re.search(r'\bфильм\w*\s+[«“"]([^»”"]+)[»”"]', claim, re.I)
    if film and all(" · " in line and ":" in line for line in usable):
        matching = [line for line in usable if film[1].casefold() in line.casefold()]
        if not matching:
            return "TABLE_SUBJECT_MISMATCH", "Выбранная строка относится к другому фильму."
        audience = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:млн\.?|миллион\w*)\s+зрител", claim, re.I)
        if audience and not any(re.search(
            rf"зрители\s*\(млн\.?\)\s*:\s*{re.escape(audience[1].replace(',', '.'))}(?![.\d])",
            line.replace(",", "."), re.I,
        ) for line in matching):
            return "TABLE_VALUE_MISMATCH", "Число зрителей не подтверждается строкой фильма."
    if re.search(r"\b(?:индекс|уровень)\b.*\bвысок\w*", claim, re.I) and not any(
        re.search(r"\b(?:высок\w*|high)\b", line, re.I) for line in usable
    ):
        return "MISSING_ASSESSMENT", "Числовой показатель сам по себе не подтверждает оценку."
    if re.search(r"\b(?:признани\w* критик\w*|одобрени\w* критик\w*|critical acclaim)", claim, re.I):
        if not any(re.search(r"\b(?:критик\w*|рецензент\w*|critic\w*|reviewer\w*)", line, re.I)
                   and re.search(r"признан|положительн|высоко оцен|похвал|одобр|восторж|acclaim|prais|positive", line, re.I)
                   for line in usable):
            return "MISSING_CRITICAL_RECEPTION", "Источник не подтверждает положительную оценку критиков."
        if re.search(r"\b(?:исполнял\w*|кавер\w*)", claim, re.I) and not any(
            re.search(r"\b(?:исполн\w*|кавер\w*|cover\w*|perform\w*)", line, re.I) for line in usable
        ):
            return "MISSING_PERFORMANCE", "Оценка критиков не подтверждает исполнение другими музыкантами."
    # A decision by a standing body is not automatically a vote by the full assembly.
    body = re.search(r"\b((?:верховн\w+|государственн\w+|федеральн\w+|национальн\w+) "
                     r"(?:совет|дум[аы]|собрание|парламент))\s+([А-ЯЁ]{2,})\s+"
                     r"(?:признал|утвердил|принял|постановил|решил|одобрил)", claim, re.I)
    if body and not re.search(r"(?:президиум|комитет|бюро|совет)\s+$", claim[:body.start()], re.I):
        first, second = body[1].lower().split()
        organ = rf"{first[:-2]}\w*\s+{second[:4]}\w*\s+{re.escape(body[2])}\b"
        relevant = [line for line in usable if re.search(organ, line, re.I)]
        if relevant and all(re.search(rf"\b(?:президиум|комитет|бюро|совет)\w*\s+{organ}", line, re.I)
                            and not re.search(rf"{re.escape(body[1])}\s+{re.escape(body[2])}\s+"
                                              r"(?:признал|утвердил|принял|постановил|решил|одобрил)", line, re.I)
                            for line in relevant):
            return "DECISION_BODY_MISMATCH", "Свидетельство относит решение к другому органу."
    return None
