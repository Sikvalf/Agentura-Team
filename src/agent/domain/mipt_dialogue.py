"""Bounded context from the last completed exchange in the current group."""

import json
import re

from .mipt_models import Understanding
from .mipt_understanding import budget_reply


def dialogue_context(snapshot: dict) -> dict:
    last = snapshot.get("result")
    if not snapshot.get("group_id") or not last:
        return {}
    context = {
        "current_constraints": snapshot.get("trip_constraints", {}),
        "last_outcome": last["outcome_type"],
        "last_agent_message": (last.get("decision_rationale") or last.get("answer") or "")[:450],
    }
    if last.get("issues"):
        context["issues"] = last["issues"][:4]
    if last.get("budget_condition") or last.get("price_is_partial"):
        context["unconfirmed_price"] = True
    # Ignore interrupted turns, retries and the new user message.
    results = snapshot.get("results", [])
    if results:
        run = results[-1]["run_id"]
        messages = snapshot["messages"]
        for i in range(len(messages) - 1, 0, -1):
            if messages[i].get("run_id") == run and messages[i - 1]["role"] == "user":
                context["last_user_message"] = messages[i - 1]["text"][:300]
                break
    return context


def model_input(text: str, context: dict) -> str:
    if not context:
        return text
    return json.dumps(
        {"context": context, "message": text}, ensure_ascii=False, separators=(",", ":")
    )


def follow_up(text: str, group_id: str | None, context: dict) -> Understanding | None:
    """Resolve short replies whose semantics depend on the last agent action."""
    if not group_id:
        return None
    phrase = " ".join(text.lower().replace("ё", "е").split()).rstrip("?!.,")
    phrase = phrase.removeprefix("а ")
    if re.fullmatch(
        r"(?:(?:есть|бывает|можно)(?: ли)? )?(?:прям(?:ой|ые)(?: (?:рейс|перелет)ы?)?|без пересад(?:ок|ки))(?: есть)?",
        phrase,
    ) and ("?" in text or "есть" in phrase):
        return Understanding(intent="direct_flight_query", group_id=group_id)
    if context and phrase in {"бюджет", "лимит", "изменить бюджет", "поменять бюджет"}:
        note = (
            "Для прямого рейса смена бюджета не поможет. "
            if "NO_DIRECT_FLIGHT" in context.get("issues", [])
            else ""
        )
        return Understanding(
            intent="clarification",
            group_id=group_id,
            questions=[note + "Какой новый бюджет поездки в рублях вы хотите установить?"],
        )
    # A release only applies to an existing user override, never to the profile.
    previous = context.get("current_constraints", {})
    if previous and "?" not in text:
        releases = {
            "direct_only": r"(?:(?:снимаю|забудь|убери) [^,;0-9]{0,40}прям\w* (?:рейс|перелет)\w*[,;] )?(?:теперь )?(?:пересадки допустимы|можно с пересадкой)",
            "free_cancellation_required": r"бесплатная отмена (?:больше )?не (?:нужна|обязательна)",
            "avoid_early_departure": r"(?:ранний вылет|вылететь пораньше) (?:теперь )?(?:допустим|можно|подходит)",
        }
        for field, pattern in releases.items():
            if previous.get(field) and re.fullmatch(pattern + r"(?:, остальное оставь)?", phrase):
                return Understanding(
                    intent="replanning", group_id=group_id, constraints={field: False}
                )
    absolute = re.fullmatch(
        r"(?:измени(?:ть)?|поменяй|поменять|установи(?:ть)?|замени(?:ть)?) (?:бюджет|лимит) (?:на |до )?(.+)",
        phrase,
    )
    if absolute:
        value = budget_reply(absolute[1])
        if value is not None:
            return Understanding(
                intent="replanning", group_id=group_id, constraints={"budget_rub": value}
            )
    relative = re.fullmatch(
        r"(?:если )?(увеличить|увеличь|сократить|сократи|уменьшить|уменьши|снизить|снизь) на (.+)",
        phrase,
    )
    if relative and context.get("current_constraints", {}).get("budget_rub") is not None:
        value = budget_reply(relative[2])
        if value is not None:
            return Understanding(
                intent="replanning",
                group_id=group_id,
                budget_delta_rub=value if relative[1].startswith("увелич") else -value,
            )
    if context.get("last_outcome") == "recommendation":
        if phrase in {"подешевле", "можно подешевле", "есть дешевле", "что-нибудь дешевле"}:
            return Understanding(intent="cheaper", group_id=group_id)
        if phrase in {
            "да",
            "подходит",
            "да, подходит",
            "оставь первый вариант",
            "оставь этот вариант",
        }:
            if context.get("unconfirmed_price"):
                return Understanding(
                    intent="clarification",
                    group_id=group_id,
                    questions=[
                        "Стоимость ещё не подтверждена. Уточните итоговый бюджет или недостающий тариф."
                    ],
                )
            return Understanding(intent="keep_offer", group_id=group_id)
    return None
