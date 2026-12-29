"""Deterministic fallback and shared travel vocabulary."""

from __future__ import annotations

import re
from datetime import date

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
    dates = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", normalized)
    date_range = re.search(
        rf"с\s+(\d{{1,2}})\s+по\s+(\d{{1,2}})\s+({'|'.join(MONTHS)})\s+(\d{{4}})",
        normalized,
    )
    if date_range:
        start, end, month, year = date_range.groups()
        start_date = date(int(year), MONTHS.index(month) + 1, int(start))
        end_date = date(int(year), MONTHS.index(month) + 1, int(end))
    elif dates:
        start_date = date.fromisoformat(dates[0])
        if len(dates) > 1:
            end_date = date.fromisoformat(dates[1])
    return start_date, end_date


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
    invalid_dates = False
    try:
        start, end = explicit_dates(normalized)
        if start:
            constraints.start_date = start
        if end:
            constraints.end_date = end
    except ValueError:
        invalid_dates = True

    if "только прям" in normalized or "без пересадок" in normalized:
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

    budget_delta = None
    delta_match = re.search(
        r"бюджет\w*\s+(?:сократ\w*|уменьш\w*)\s+на\s+([\d\s]+)(тыс\w*)?", normalized
    )
    if delta_match:
        budget_delta = -_number(delta_match[1]) * (1000 if delta_match[2] else 1)
    else:
        absolute_match = re.search(
            r"(?:бюджет\s+до|бюджет\s+|в\s+пределах|улож\w+(?:\s+бы)?\s+в|максимум\s+)\s*([\d\s]+)(тыс\w*)?",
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
    elif group_id is None or invalid_dates:
        intent = "clarification"
    elif constraints.confirmation_requested:
        intent = "confirmation"
    elif is_replanning or budget_delta is not None:
        intent = "replanning"
    else:
        intent = "planning"

    questions = []
    if invalid_dates:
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
