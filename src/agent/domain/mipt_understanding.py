"""Deterministic fallback. Both extractors use the same explicit-field checks."""

import re

from .mipt_fields import DESTINATIONS
from .mipt_models import RequestExtraction, TripConstraints, Understanding
from .mipt_validation import validate_extraction


def _policy_question(text: str) -> bool:
    if re.search(r"\b(?:подбер\w*|пересобери|подтверди|сразу оформ\w*|забронируй)\b", text):
        return False
    return bool(
        re.search(
            r"что считается|как вы это учитываете|всегда ли пакетный тур|как оформить тур", text
        )
        or (
            re.search(
                r"\b(?:как(?! обязательн)|какие|когда|можно ли|вернут ли|есть ли|что такое)\b", text
            )
            and re.search(r"отмен|возврат|вернут|правил|тариф|багаж|пересад|завтрак|wi-fi", text)
        )
        or re.fullmatch(
            r"(?:пересадки допустимы|можно с пересадкой|бесплатная отмена не нужна)\?", text
        )
    )


def parse_user_request(user_request: str, group_id: str | None = None) -> Understanding:
    text = " ".join(user_request.casefold().replace("ё", "е").split())
    if _policy_question(text):
        return Understanding(intent="info", group_id=group_id)
    if not group_id:
        return Understanding(
            intent="clarification",
            questions=["Уточните группу или направление, точные даты и состав путешественников."],
        )

    constraints = TripConstraints()
    named = [
        code
        for code, name in DESTINATIONS.items()
        if re.search(rf"\b(?:{name}|{code.lower()})\b", text)
        and not re.search(rf"\bне (?:хочу )?(?:(?:в|на) )?(?:{name}|{code.lower()})\b", text)
    ]
    if len(named) == 1:
        constraints.destination = named[0]
    elif not named and re.search(
        r"\b(?:хочу|летим|поездк\w*|перелет|отдых|поехать|улететь) в (?!пределах\b|отпуск\b)[а-яa-z]+",
        text,
    ):
        return Understanding(
            intent="clarification",
            group_id=group_id,
            questions=["Уточните направление из каталога."],
        )

    if "пересадки допустимы" in text or "можно с пересадкой" in text:
        constraints.direct_only = False
    if "бесплатн" in text and "отмен" in text:
        constraints.free_cancellation_required = not bool(
            re.search(r"бесплатн\w+ отмен\w*\s+(?:больше )?не (?:нужна|обязательна)", text)
        )
    if "пакетный тур" in text or "пакетный вариант" in text:
        constraints.package_allowed = True
    if re.search(r"\b(?:подтверди|оформи|оформить|забронируй)\b", text):
        intent = "confirmation"
        if re.search(r"\bтур\b", text):
            constraints.package_requested = True
            constraints.package_allowed = True
    elif re.search(
        r"\b(?:оставь|добав|сократ|теперь|пересобери|тот же|текущими требованиями)", text
    ):
        intent = "replanning"
    else:
        intent = "planning"

    result = validate_extraction(
        text, group_id, RequestExtraction(intent=intent, constraints=constraints)
    )
    if result.budget_delta_rub is not None and result.intent == "planning":
        result.intent = "replanning"
    return result
