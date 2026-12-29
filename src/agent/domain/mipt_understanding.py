"""Deterministic fallback and shared travel vocabulary."""

from __future__ import annotations

import re
from datetime import date, datetime

from .mipt_models import TripConstraints, Understanding

DESTINATIONS = {
    "IST": r"стамбул\w*",
    "DXB": r"дуба[йея]\w*",
    "BKK": r"бангкок\w*",
    "AYT": r"антал\w*",
    "BCN": r"барселон\w*",
    "HKT": r"пхукет\w*",
}
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()


def _number(value: str) -> int:
    return int(re.sub(r"\D", "", value))


def explicit_dates(normalized: str) -> tuple[date | None, date | None]:
    """Dates that can be checked exactly without guessing the year."""
    start_date = end_date = None
    dates = re.findall(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})\b", normalized)
    if len(dates) > 2:
        raise ValueError("Too many dates")
    date_range = re.search(
        rf"с\s+(\d{{1,2}})\s+по\s+(\d{{1,2}})\s+({'|'.join(MONTHS)})\s+(\d{{4}})",
        normalized,
    )
    if date_range:
        start, end, month, year = date_range.groups()
        start_date = date(int(year), MONTHS.index(month) + 1, int(start))
        end_date = date(int(year), MONTHS.index(month) + 1, int(end))
    elif dates:
        parsed = [
            datetime.strptime(d, "%d.%m.%Y").date() if "." in d else date.fromisoformat(d)
            for d in dates
        ]
        if len(parsed) == 1 and re.search(
            r"\b(?:до|по|возвращение|обратно)\s*$", normalized.split(dates[0])[0]
        ):
            end_date = parsed[0]
        else:
            start_date = parsed[0]
            if len(parsed) == 2:
                end_date = parsed[1]
    return start_date, end_date


def explicit_group_size(text: str) -> int | None:
    match = re.search(
        r"\b(\d{1,4})\s*(?:человек\w*|чел|путешественник\w*|турист\w*|участник\w*)\b"
        r"|\b(?:нас|группа из)\s+(\d{1,4})\b",
        text,
    )
    return int(match[1] or match[2]) if match else None


def budget_reply(text: str) -> int | None:
    """A standalone reply to a budget prompt, including 140к and 140k."""
    match = re.fullmatch(
        r"(\d{1,3}(?: \d{3})+|\d{1,12})\s*(тыс\w*\.?|[кk])?\s*(?:руб\w*\.?|₽)?", text
    )
    if match and (match[2] or len(match[1].replace(" ", "")) >= 5):
        return _number(match[1]) * (1000 if match[2] else 1)
    return None


PROFILE_REPLY = "Даты и состав группы"


def profile_reply(text: str) -> bool:
    return text.strip().rstrip(".!").casefold() == PROFILE_REPLY.casefold()


def parse_user_request(user_request: str, group_id: str | None = None) -> Understanding:
    text = " ".join(user_request.split())
    normalized = text.casefold().replace("ё", "е")
    constraints = TripConstraints()
    for code, name in DESTINATIONS.items():
        if re.search(rf"\b(?:{name}|{code.lower()})\b", normalized):
            constraints.destination = code
            break
    nights = re.search(r"\b([1-9]\d*)\s+ноч(?:ь|и|ей)\b", normalized)
    if nights:
        constraints.nights = int(nights[1])
    size = explicit_group_size(normalized)
    if size:
        constraints.group_size = size
    invalid_dates = False
    try:
        start, end = explicit_dates(normalized)
        if start:
            constraints.start_date = start
        if end:
            constraints.end_date = end
    except ValueError:
        invalid_dates = True

    if (
        "только прям" in normalized
        or "без пересадок" in normalized
        or re.search(r"(?<!не )\b(?:хочу|нужен) прямой (?:рейс|перелет)", normalized)
    ):
        constraints.direct_only = True
    if "пересадки допустимы" in normalized or "можно с пересадкой" in normalized:
        constraints.direct_only = False
    if re.search(r"только\s+(?:отель\s+)?5\s*\*", normalized):
        constraints.min_stars = 5
    if "багаж обязат" in normalized or "обязательно с багажом" in normalized:
        constraints.baggage_required = True
    if "без раннего вылета" in normalized or "ранний вылет не подходит" in normalized:
        constraints.avoid_early_departure = True
    if "без ночного прилета" in normalized:
        constraints.avoid_night_arrival = True
    if "не предлагай" in normalized and "без завтрака" in normalized:
        constraints.breakfast_required = True
    if "бесплатн" in normalized and "отмен" in normalized and group_id:
        constraints.free_cancellation_required = True
    if re.search(r"бесплатн\w+ отмен\w*\s+(?:не нужна|не обязательна)", normalized):
        constraints.free_cancellation_required = False
    if "пакетный тур" in normalized or "пакетный вариант" in normalized:
        constraints.package_allowed = True
    if "без пакетного тура" in normalized or "пакетный тур не нужен" in normalized:
        constraints.package_allowed = False
    package_forbidden = (
        "package_allowed" in constraints.model_fields_set and not constraints.package_allowed
    )
    if (
        not package_forbidden
        and "тур" in normalized
        and ("оформ" in normalized or "сразу" in normalized)
    ):
        constraints.package_requested = True
        constraints.package_allowed = True
    if "без превышения бюджета" in normalized:
        constraints.reject_if_impossible = True
    if "подтверди" in normalized or "оформи" in normalized or "оформить" in normalized:
        constraints.confirmation_requested = True

    child_match = re.search(r"ребен(?:ок|ка)\s+(\d{1,2})\s+лет", normalized)
    if (
        child_match
        and int(child_match[1]) < 18
        and ("добав" in normalized or "присоедин" in normalized)
    ):
        constraints.added_child_age = int(child_match.group(1))

    reply = budget_reply(normalized)
    if reply is not None:
        constraints.budget_rub = reply
    budget_delta = None
    delta_match = re.search(
        r"бюджет\w*\s+(?:сократ\w*|уменьш\w*)\s+на\s+(\d[\d\s]*)(тыс\w*)?", normalized
    )
    if delta_match:
        budget_delta = -_number(delta_match[1]) * (1000 if delta_match[2] else 1)
    else:
        absolute_match = re.search(
            r"(?:бюджет\s+до|бюджет\s+|в\s+пределах|улож\w+(?:\s+бы)?\s+в|максимум\s+)\s*(\d[\d\s]*)(тыс\w*)?",
            normalized,
        )
        if absolute_match:
            constraints.budget_rub = _number(absolute_match[1]) * (1000 if absolute_match[2] else 1)
        else:
            money_match = re.search(
                r"(?:за|на|в)\s+([\d][\d\s]*?)\s*(тыс\w*|рубл\w*|руб|₽)", normalized
            )
            if money_match:
                amount = _number(money_match[1])
                constraints.budget_rub = (
                    amount * 1000 if money_match[2].startswith("тыс") else amount
                )

    is_info = any(
        marker in normalized
        for marker in (
            "можно ли у вас",
            "что считается",
            "всегда ли пакетный тур",
            "как вы это учитываете",
        )
    )
    is_replanning = any(
        marker in normalized
        for marker in (
            "оставь",
            "добав",
            "сократ",
            "теперь",
            "пересобери",
            "тот же",
            "текущими требованиями",
        )
    )

    if is_info and not constraints.confirmation_requested:
        intent = "info"
    elif group_id is None or invalid_dates or size == 0:
        intent = "clarification"
    elif constraints.confirmation_requested:
        intent = "confirmation"
    elif is_replanning or budget_delta is not None:
        intent = "replanning"
    else:
        intent = "planning"

    questions = []
    if size == 0:
        questions.append("Сколько человек едет? Укажите хотя бы одного участника.")
    elif invalid_dates:
        questions.append("Укажите корректные даты поездки.")
    elif intent == "clarification":
        questions.append("Уточните группу или направление, точные даты и состав путешественников.")

    return Understanding(
        group_id=group_id,
        intent=intent,
        constraints=constraints,
        budget_delta_rub=budget_delta,
        questions=questions,
    )
