"""Deterministic baseline parser for the fixed MIPT evaluation scenarios.

The LLM extractor can replace this parser later without changing the planner contract.
"""

from __future__ import annotations

import re

from .mipt_models import TripConstraints, Understanding


def _number(value: str) -> int:
    return int(re.sub(r"\D", "", value))


def parse_user_request(user_request: str, group_id: str | None = None) -> Understanding:
    text = " ".join(user_request.split())
    normalized = text.casefold().replace("ё", "е")
    constraints = TripConstraints()

    if "только прям" in normalized or "без пересадок" in normalized:
        constraints.direct_only = True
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
    if "пакетный тур" in normalized or "пакетный вариант" in normalized:
        constraints.package_allowed = True
    if "тур" in normalized and ("оформ" in normalized or "сразу" in normalized):
        constraints.package_requested = True
        constraints.package_allowed = True
    if "без превышения бюджета" in normalized:
        constraints.reject_if_impossible = True
    if "подтверди" in normalized or "оформи" in normalized or "оформить" in normalized:
        constraints.confirmation_requested = True

    child_match = re.search(r"ребен(?:ок|ка)\s+(\d{1,2})\s+лет", normalized)
    if child_match and ("добав" in normalized or "присоедин" in normalized):
        constraints.added_child_age = int(child_match.group(1))

    budget_delta = None
    delta_match = re.search(r"бюджет\w*\s+(?:сократ\w*|уменьш\w*)\s+на\s+([\d\s]+)", normalized)
    if delta_match:
        budget_delta = -_number(delta_match.group(1))
    else:
        absolute_match = re.search(
            r"(?:бюджет\s+до|бюджет\s+|в\s+пределах|улож\w+\s+в)\s*([\d\s]+)",
            normalized,
        )
        if absolute_match:
            constraints.budget_rub = _number(absolute_match.group(1))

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
    elif group_id is None:
        intent = "clarification"
    elif constraints.confirmation_requested:
        intent = "confirmation"
    elif is_replanning or budget_delta is not None:
        intent = "replanning"
    else:
        intent = "planning"

    questions = []
    if intent == "clarification":
        questions.append("Уточните группу или направление, точные даты и состав путешественников.")

    return Understanding(
        group_id=group_id,
        intent=intent,
        constraints=constraints,
        budget_delta_rub=budget_delta,
        questions=questions,
    )
