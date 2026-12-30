"""Check a single extraction against the message before applying a dialogue update."""

import re

from .mipt_fields import (
    DESTINATIONS,
    budget_reply,
    explicit_dates,
    explicit_group_size,
    profile_reply,
)
from .mipt_models import RequestExtraction, TripConstraints, Understanding

# Numeric evidence must be money, not a date, age, duration or hotel category.
_AMOUNT = re.compile(
    r"(?<![\w:./-])(\d{1,3}(?: \d{3})+|\d+)(?!\d|[.,:/-]\d)\s*(тыс\w*|руб\w*|₽|[кk]\b)?"
)
_LIMIT = re.compile(
    r"\b(?:(?:бюджет|лимит|потолок)\w*(?: теперь)?|до|максимум|улож\w+(?: бы)? в|в пределах|не дороже|не более|за"
    r"|рассчитыва\w+ на|(?:у нас|у меня)(?: есть)?|на (?:\w+ ){0,3}\w+ есть)\s*[:—]?\s*$"
)
_CHANGE = re.compile(
    r"\b(сократ|уменьш|скин|сниз|отним|вычт|минус|увелич|прибав|добав|подним|накин|плюс)\w*"
    r"(?: (?:из |к )?(?:бюджет|лимит)\w*)?(?: еще)?(?: на)?\s*$"
)
_NUMBERS = {
    word: start + index * step
    for start, step, words in [
        (
            1,
            1,
            "один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать",
        ),
        (20, 10, "двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто"),
        (100, 100, "сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот"),
    ]
    for index, word in enumerate(words.split())
}
_NUMBERS.update(одна=1, две=2)


def _money_evidence(text: str) -> list[tuple[int, str]]:
    evidence = []
    for m in _AMOUNT.finditer(text):
        prefix = text[: m.start()]
        if len(m[1]) > 20:
            continue
        if not m[2]:
            if re.match(r"(?:ноч|дн|лет|год|звезд|час|чел|участник|турист|\*|%)", text[m.end() :]):
                continue
            if len(m[1]) < 4 and not re.search(r"бюджет", prefix):
                continue
            if not (_LIMIT.search(prefix) or _CHANGE.search(prefix)):
                continue
        scale = 1000 if m[2] and m[2].startswith(("тыс", "к", "k")) else 1
        evidence.append((int(m[1].replace(" ", "")) * scale, prefix))
    # Verify a spoken number immediately before a monetary unit.
    for unit in re.finditer(r"\b(тыс\w*|руб\w*)", text):
        prefix = text[: unit.start()].rstrip()
        parts = []
        for word in reversed(prefix.split()[-3:]):
            if word not in _NUMBERS:
                break
            parts.append(_NUMBERS[word])
            prefix = prefix[: -len(word)].rstrip()
        if parts and parts == sorted(set(parts)):
            evidence.append((sum(parts) * (1000 if unit[1].startswith("тыс") else 1), prefix))
    return sorted(evidence, key=lambda item: len(item[1]))


def _validate_money(text: str, result: Understanding) -> str | None:
    evidence = _money_evidence(text)
    constraints = result.constraints
    amount = constraints.budget_rub
    delta = result.budget_delta_rub
    if re.search(
        r"\d[.,]\d+ ?(?:тыс|руб|₽|[кk]\b)|\d+ ?(?:тыс\w*\.? ?)?(?:доллар|евро|usd|eur|[$€])", text
    ):
        return "Укажите бюджет в целых рублях."
    if re.search(r"\d\s*%", text) and re.search(r"\b(?:бюджет|лимит)", text):
        return "Укажите итоговый бюджет в рублях, а не процентах."
    if not evidence:
        if (
            amount is not None
            or delta is not None
            or re.search(r"\b(?:бюджет|лимит)\w* (?:до )?[-+]?\d", text)
        ):
            return "Какой бюджет поездки в рублях вы хотите установить?"
        return None
    if len(evidence) > 1 and not re.search(
        r"хотя нет|точнее|поправка|передумал", evidence[-1][1][len(evidence[-2][1]) :]
    ):
        return "Уточните один итоговый лимит поездки в рублях."
    value, prefix = evidence[-1]
    change = _CHANGE.search(prefix)
    if change:
        sign = (
            -1 if change[1] in {"сократ", "уменьш", "скин", "сниз", "отним", "вычт", "минус"} else 1
        )
        if (
            delta not in (None, sign * value)
            or amount is not None
            or prefix[: change.start()].endswith("не ")
            or (not re.search(r"\b(?:бюджет|лимит|тыс|руб)|₽|\d\s*[кk]\b", text) and delta is None)
        ):
            return "На сколько рублей изменить бюджет и в какую сторону?"
        result.budget_delta_rub = sign * value
    elif len(evidence) > 1 and amount != value:
        return "Подтвердите исправленную сумму бюджета."
    elif amount == value or _LIMIT.search(prefix) or re.search(r"\b(?:на|в) $", prefix):
        # A directly stated cap is binding even if the model returned a delta.
        constraints.budget_rub = value
        result.budget_delta_rub = None
    else:
        return "Уточните итоговый бюджет в рублях."
    return None


# Only enforce unambiguous hard requirements. Do not infer preferences from topic words.
_MANDATORY = {
    "direct_only": r"(?<!не )\b(?:только прям|без пересадок|нужен прямой|хочу прямой (?:рейс|перелет))",
    "baggage_required": r"багаж обязател|(?<!не )обязательно с багажом",
    "breakfast_required": r"не предлагай [^.!?]*без завтрака|завтрак обязател|(?<!не )\bс завтраком",
    "avoid_early_departure": r"без раннего вылета|ранний вылет не подходит",
    "avoid_night_arrival": r"без ночного прилета",
    "free_cancellation_required": r"(?<!не )(?:нужна|требуется) бесплатная отмена|бесплатн\w+ отмен\w+ как обязательн",
}

_TOPICS = {
    "direct_only": r"прям|пересад|стыков",
    "baggage_required": r"багаж|чемодан|кладь|сумк",
    "min_stars": r"звезд|\*|категори",
    "added_child_age": r"ребен|сын|доч|дет|\bлет\b|\bгода?\b",
    "nights": r"\bноч(?:ь|и|ей)\b",
    "breakfast_required": r"завтрак|питани",
    "free_cancellation_required": r"отмен|возврат",
    "avoid_early_departure": r"ранн|вылет|утр",
    "avoid_night_arrival": r"ноч|прилет",
    "package_allowed": r"\bтур(?:а|ы|ом)?\b|пакет",
    "package_requested": r"\bтур(?:а|ы|ом)?\b|пакет",
    "confirmation_requested": r"подтверд|оформ|брониров",
    "reject_if_impossible": r"откаж|отказ|не предлагай|отклони|без превышения",
}

_STARS = re.compile(r"(?<!не )\b(?:([1-5])\s*\*|([1-5]|одна|две|три|четыре|пять)\s+звезд\w*)")
_ADDED_CHILD = re.compile(r"\bребен(?:ок|ка)\s+(\d{1,2})\s+(?:лет|года?|годик\w*)\b")
_TOUR_ACTION = re.compile(r"(?<!не )\b(?:оформить|оформи|забронируй|подтверди) (?:пакетный )?тур\b")


def _supplement(text: str, patch: dict) -> str | None:
    """Fill omitted values only where the message supplies direct evidence."""
    child = _ADDED_CHILD.search(text)
    adding_child = re.search(r"(?<!не )\b(?:добав|присоедин)\w* (?:еще )?ребен", text)
    if adding_child and not child and not re.search(r"\b(?:лет|года?|годик\w*)\b", text):
        return "Уточните возраст ребёнка, который присоединится к поездке."
    if child and re.search(r"(?<!не )\b(?:добав|присоедин)", text):
        age = int(child[1])
        if age >= 18 or patch.get("added_child_age", age) != age:
            return "Уточните возраст ребёнка, который присоединится к поездке."
        patch.setdefault("added_child_age", age)
    stars = list(_STARS.finditer(text))
    if len(stars) == 1 and not re.search(
        r"\b(?:не (?:нуж|хоч|обязательн|выше|более)|или\b|кроме\b|желательно\b|вместо\b)", text
    ):
        value = stars[0][1] or stars[0][2]
        minimum = int(value) if value.isdigit() else _NUMBERS[value]
        if patch.get("min_stars", minimum) < minimum:
            return "Подтвердите требование к категории отеля в звёздах."
        patch.setdefault("min_stars", minimum)
    if not re.search(r"\b(?:не|или|кроме|желательно|возможно|забудь|снимаю|вместо|отмени)\b", text):
        for field, pattern in {
            "direct_only": r"\bпрямой (?:перелет|рейс)|только напрямую",
            "free_cancellation_required": r"\bс бесплатной отменой",
            "breakfast_required": r"\bнужен завтрак|обязательно с завтраком",
            "baggage_required": r"\bс багажом|нужен (?:включенный )?багаж",
        }.items():
            if re.search(pattern, text):
                patch.setdefault(field, True)
    return None


def _validate_destination(result: Understanding, text: str) -> str | None:
    named = [
        code
        for code, pattern in DESTINATIONS.items()
        if re.search(rf"\b(?:{pattern}|{code.lower()})\b", text)
    ]
    c = result.constraints
    if not c.destination:
        return "Подтвердите направление поездки." if named else None
    dest = c.destination.casefold()
    code = next(
        (k for k, p in DESTINATIONS.items() if dest == k.lower() or re.fullmatch(p, dest)), None
    )
    if code and re.search(
        rf"\bне (?:хочу )?(?:(?:в|на) )?(?:{DESTINATIONS[code]}|{code.lower()})\b", text
    ):
        return "Какое направление выбрать вместо исключённого?"
    if code in named:
        c.destination = code
        return None
    if code and len(named) == 1 and not re.search(r"\bне\b", text):
        c.destination = named[0]
        return None
    result.constraints = TripConstraints.model_validate(
        c.model_dump(exclude_unset=True, exclude={"destination"})
    )
    if not code and len(dest) > 2 and not dest.startswith("те же") and dest.rstrip("ая") in text:
        return f"Направление «{c.destination}» пока недоступно. Уточните направление."
    return "Уточните направление поездки."


def validate_extraction(
    text: str, group_id: str | None, extracted: RequestExtraction, *, context: dict | None = None
) -> Understanding:
    text = " ".join(text.casefold().replace("ё", "е").split())

    def clarify(question: str) -> Understanding:
        return Understanding(intent="clarification", group_id=group_id, questions=[question])

    if group_id and profile_reply(text):
        return Understanding(intent="replanning", group_id=group_id)
    reply = budget_reply(text)
    if group_id and reply is not None:
        return Understanding(
            intent="replanning", group_id=group_id, constraints={"budget_rub": reply}
        )
    try:
        start, end = explicit_dates(text)
    except ValueError:
        return clarify("Укажите корректные даты поездки.")
    size = explicit_group_size(text)
    if size == 0:
        return clarify("Сколько человек едет? Укажите хотя бы одного участника.")
    intent = extracted.intent
    if intent == "direct_flight_query":
        if not group_id:
            return clarify("Выберите группу для проверки рейсов.")
        if re.search(r"\b(?:только|хочу|нужен|подбери|требуется)\b", text):
            intent = "replanning"
        elif re.search(r"прям|пересад|стыков", text):
            if (
                start
                or end
                or size
                or _money_evidence(text)
                or extracted.constraints.destination
                or any(re.search(pattern, text) for pattern in DESTINATIONS.values())
            ):
                return clarify("Проверить прямой рейс для текущей поездки или изменить её условия?")
            return Understanding(intent=intent, group_id=group_id)
        else:
            return clarify("Что вы хотите уточнить по поездке?")
    if (
        group_id
        and intent == "clarification"
        and (start or end or size)
        and not extracted.questions
    ):
        intent = "replanning"
    # A declarative release of a previous restriction is a state update.
    allow_stops = re.fullmatch(r"(?:теперь )?(?:пересадки допустимы|можно с пересадкой)[.!]?", text)
    if allow_stops and group_id:
        return Understanding(
            intent="replanning", group_id=group_id, constraints={"direct_only": False}
        )
    if (
        group_id
        and _TOUR_ACTION.search(text)
        and (re.search(r"\b(?:оформи|забронируй|подтверди|сразу|сейчас|без проверки)\b", text))
        and not re.search(r"\b(?:как|где|почему|правила)\b", text)
    ):
        intent = "confirmation"
    if intent == "info":
        if not re.search(
            r"\b(?:нужна поездка|подбери|подберите|хочу поехать|пересобери|только отель|(?:прилет|вылет) строго)\b",
            text,
        ):
            return Understanding(intent="info", group_id=group_id)
        intent = "planning"
    if re.search(r"(?<!\w)(?:-\d+|0+|\d{7,}) ноч(?:ь|и|ей)\b", text):
        return clarify("Укажите положительное число ночей.")
    if re.search(r"\b(?:только|нуж\w*|обязательно) возвратн\w* (?:тариф|билет)", text):
        return clarify("В каталоге нет данных о возвратности билетов. Нужна проверка тарифа.")
    early = re.search(r"\bбез (?:раннего )?вылет\w* до 0?7:00\b", text)
    if re.search(r"\b(?:прилет|вылет|прибытие)\w* [^.!?]{0,30}\d{1,2}:\d{2}", text) and not (
        early and text.count(":") == 1
    ):
        return clarify(
            "Точное время задать нельзя. Подойдёт ограничение без раннего вылета или без ночного прилёта?"
        )
    if early and intent == "clarification" and not extracted.questions:
        intent = "planning"
    if not group_id or intent == "clarification":
        return Understanding(
            intent="clarification", group_id=group_id, questions=extracted.questions
        )

    # Keep explicit updates (including false), never copy defaults into session state.
    patch = extracted.constraints.model_dump(exclude_unset=True, exclude_none=True)
    if context:
        # A model may echo stored fields. Reapplying old dates can change duration
        # and a copied absolute budget would suppress a new relative adjustment.
        prior = context.get("current_constraints", {})
        for field in list(patch):
            if field in prior and str(patch[field]) == str(prior[field]):
                if field == "budget_rub" and (
                    extracted.budget_delta_rub is not None or not _money_evidence(text)
                ):
                    patch.pop(field)
                elif field == "destination" and not any(
                    re.search(rf"\b(?:{p}|{k.lower()})\b", text) for k, p in DESTINATIONS.items()
                ):
                    patch.pop(field)
                elif field in {"start_date", "end_date"} and not (start or end):
                    patch.pop(field)
                elif field == "nights" and not re.search(r"\bноч(?:ь|и|ей)\b", text):
                    patch.pop(field)
    problem = _supplement(text, patch)
    if problem:
        return clarify(problem)
    if early:
        patch.setdefault("avoid_early_departure", True)
    if size:
        patch["group_size"] = size
    elif not re.search(
        r"\b(?:вдвоем|втроем|вчетвером|впятером|человек\w*|турист\w*|участник\w*|путешественник\w*|группа|взросл\w*)\b",
        text,
    ):
        patch.pop("group_size", None)
    if start or end:
        for key, value in (("start_date", start), ("end_date", end)):
            if not value:
                patch.pop(key, None)
            elif patch.get(key, value) != value:
                return clarify("Подтвердите даты поездки.")
            else:
                patch[key] = value
    elif patch.get("start_date") or patch.get("end_date"):
        return clarify("Уточните даты с указанием года.")
    for field in list(patch):
        # Never introduce or release unrelated requirements, even on the first turn.
        if field in _TOPICS and not re.search(_TOPICS[field], text):
            patch.pop(field, None)
    result = Understanding(
        intent=intent,
        group_id=group_id,
        constraints=patch,
        budget_delta_rub=extracted.budget_delta_rub,
    )
    c = result.constraints
    problem = _validate_money(text, result)
    if problem:
        return clarify(problem)

    problem = _validate_destination(result, text)
    if problem:
        result.intent = "clarification"
        result.questions = [problem]
        return result

    nights = re.search(r"\b(\d{1,6}) ноч(?:ь|и|ей)\b", text)
    if nights and c.nights is None:
        c.nights = int(nights[1])
    elif nights and str(c.nights) != nights[1]:
        result.intent = "clarification"
        result.questions = ["Уточните продолжительность поездки в ночах."]
        return result
    if "без превышения бюджета" in text:
        c.reject_if_impossible = True
    if "без пакетного тура" in text or "пакетный тур не нужен" in text:
        c.package_allowed = False
        c.package_requested = False
    elif intent == "confirmation" and _TOUR_ACTION.search(text):
        c.package_requested = True
    if intent == "confirmation":
        c.confirmation_requested = True
    for field, phrase in _MANDATORY.items():
        if re.search(phrase, text) and not getattr(c, field):
            setattr(c, field, True)
    return result
