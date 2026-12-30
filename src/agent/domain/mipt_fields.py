"""Explicit trip fields shared by the baseline and model validation."""

import re
from datetime import date, datetime

DESTINATIONS = {
    "IST": r"стамбул\w*",
    "DXB": r"дуба[йея]\w*",
    "BKK": r"бангкок\w*",
    "AYT": r"антал\w*",
    "BCN": r"барселон\w*",
    "HKT": r"пхукет\w*",
}
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
_MONTH = "|".join(MONTHS)
_DATE = re.compile(
    rf"\b(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}\.\d{{1,2}}\.\d{{4}}|\d{{1,2}} (?:{_MONTH}) \d{{4}})\b"
)


def _parse_date(value: str) -> date:
    if " " in value:
        day, month, year = value.split()
        return date(int(year), MONTHS.index(month) + 1, int(day))
    if "." in value:
        return datetime.strptime(value, "%d.%m.%Y").date()
    return date.fromisoformat(value)


def explicit_dates(normalized: str) -> tuple[date | None, date | None]:
    """Dates that can be checked exactly without guessing the year."""
    normalized = re.sub(
        rf"\bс (\d{{1,2}}) по (\d{{1,2}}) ({_MONTH}) (\d{{4}})\b",
        r"с \1 \3 \4 по \2 \3 \4",
        normalized,
    )
    dates = list(_DATE.finditer(normalized))
    remaining = _DATE.sub("", normalized)
    if len(dates) > 2 or re.search(
        rf"\b\d{{1,2}} (?:{_MONTH})\b|\b\d{{1,2}}\.\d{{1,2}}\b(?! ?(?:тыс|руб|[кk₽]))",
        remaining,
    ):
        raise ValueError("Ambiguous dates")
    if not dates:
        return None, None
    first = _parse_date(dates[0][0])
    if len(dates) == 2:
        return first, _parse_date(dates[1][0])
    if re.search(r"\b(?:до|по|возвращение|обратно)\s*$", normalized[: dates[0].start()]):
        return None, first
    return first, None


def explicit_group_size(text: str) -> int | None:
    match = re.search(
        r"\b(\d{1,4})\s*(?:человек\w*|чел|путешественник\w*|турист\w*|участник\w*)\b"
        r"|\b(?:нас|группа из)\s+(\d{1,4})\b(?![./:-]\d|\s*(?:\d|тыс|руб|₽|[кk]\b|ноч|дн|лет|год|звезд|\*))",
        text,
    )
    if match:
        return int(match[1] or match[2])
    for count, pattern in enumerate(
        ("вдвоем|нас двое", "втроем|нас трое", "вчетвером|нас четверо", "впятером|нас пятеро"),
        start=2,
    ):
        if re.search(rf"\b(?:{pattern})\b", text):
            return count
    return None


def budget_reply(text: str) -> int | None:
    """A standalone reply to a budget prompt, including 140к and 140k."""
    match = re.fullmatch(
        r"(\d{1,3}(?: \d{3}){1,3}|\d{1,12})\s*(тыс\w*\.?|[кk])?\s*(руб\w*\.?|₽)?", text
    )
    if match and (match[2] or match[3] or len(match[1].replace(" ", "")) >= 5):
        return int(match[1].replace(" ", "")) * (1000 if match[2] else 1)
    return None


PROFILE_REPLY = "Даты и состав группы"


def profile_reply(text: str) -> bool:
    return " ".join(text.split()).rstrip(".!").casefold() == PROFILE_REPLY.casefold()
