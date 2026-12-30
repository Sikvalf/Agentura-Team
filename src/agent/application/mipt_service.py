"""Application boundary for MIPT requests; no LLM is required for this baseline."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from agent.domain.mipt_dialogue import follow_up
from agent.domain.mipt_fields import profile_reply
from agent.domain.mipt_models import InfoResult, TripConstraints, TripResult, Understanding
from agent.domain.mipt_planning import MiptPlanner
from agent.domain.mipt_rag import TravelRulesRAG
from agent.domain.mipt_understanding import parse_user_request
from agent.integrations.mipt_sqlite import GroupNotFoundError, MiptRepository

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DATABASE = PROJECT_ROOT / "data" / "mipt" / "travelers.sqlite"
DEFAULT_DOCUMENTS = PROJECT_ROOT / "data" / "mipt" / "documents"


_DATE_FIELDS = {"start_date", "end_date", "nights"}
_PROFILE_FIELDS = _DATE_FIELDS | {"group_size", "added_child_age"}


def _merge_trip(previous: dict | None, changes: dict, restore_profile: bool) -> dict:
    effective = dict(previous or {})
    # Unsupported requests are kept separate from confirmed values. A new budget
    # alone must never silently discard the party size or dates being discussed.
    pending = effective.pop("_pending", {})
    effective.update(pending)
    if restore_profile:
        return {k: v for k, v in effective.items() if k not in _PROFILE_FIELDS}
    if changes.get("start_date") and not changes.get("end_date"):
        old_end = effective.pop("end_date", None)
        old_start = effective.get("start_date")
        if old_start and old_end and not changes.get("nights"):
            duration = (date.fromisoformat(old_end) - date.fromisoformat(old_start)).days
            if duration > 0:
                effective["nights"] = duration
    if changes.get("end_date") and "nights" not in changes:
        effective.pop("nights", None)
    if changes.get("nights") and "end_date" not in changes:
        effective.pop("end_date", None)
    return {**effective, **changes}


class MiptTravelService:
    def __init__(
        self,
        database_path: str | Path = DEFAULT_DATABASE,
        documents_dir: str | Path = DEFAULT_DOCUMENTS,
    ):
        self.repository = MiptRepository(database_path)
        self.planner = MiptPlanner(self.repository)
        self.rules = TravelRulesRAG(documents_dir)

    def capabilities(self) -> dict:
        return self.repository.capabilities()

    def handle(self, user_request: str, group_id: str | None = None) -> TripResult | InfoResult:
        request = follow_up(user_request, group_id, {}) or parse_user_request(
            user_request, group_id
        )
        result, _ = self.execute(user_request, request)
        return result

    def execute(
        self,
        user_request: str,
        understanding: Understanding,
        previous: dict | None = None,
    ) -> tuple[TripResult | InfoResult, dict | None]:
        group_id = understanding.group_id
        if understanding.intent == "info":
            return self.rules.answer(user_request), None
        if understanding.intent == "keep_offer":
            return InfoResult(
                answer="Оставляем предложенный вариант. Бронирование не выполнялось."
            ), None
        if understanding.intent == "clarification" or not group_id:
            issue = "REQUEST_REQUIRES_CLARIFICATION" if group_id else "MISSING_TRIP_CONTEXT"
            if understanding.provider_unavailable:
                issue = "GIGACHAT_UNAVAILABLE"
            return TripResult(
                outcome_type="clarification",
                group_id=group_id,
                decision_rationale=" ".join(understanding.questions)
                or (
                    "Выберите группу путешественников."
                    if not group_id
                    else "Уточните условия поездки."
                ),
                issues=[issue],
            ), None
        try:
            if understanding.intent == "direct_flight_query":
                # Check the current itinerary without persisting the hypothetical requirement.
                probe = _merge_trip(previous, {"direct_only": True}, False)
                result = self.planner.plan(group_id, TripConstraints.model_validate(probe))
                if "NO_DIRECT_FLIGHT" in result.issues:
                    return InfoResult(
                        answer="Нет, в каталоге по этому маршруту все рейсы с пересадкой. Увеличение бюджета не поможет."
                    ), None
                if result.outcome_type == "recommendation" and result.recommended_flight_id:
                    result.decision_rationale = "Есть прямой рейс. " + result.decision_rationale
                return result, None
            changes = understanding.constraints.model_dump(exclude_unset=True)
            effective = _merge_trip(previous, changes, profile_reply(user_request))
            budget_delta = (
                understanding.budget_delta_rub if changes.get("budget_rub") is None else None
            )
            if budget_delta is not None:
                budget = effective.get("budget_rub")
                if budget is None:
                    budget = self.repository.get_group(group_id)["budget_rub"]
                effective["budget_rub"] = budget + budget_delta
                if effective["budget_rub"] < 0:
                    return TripResult(
                        outcome_type="clarification",
                        group_id=group_id,
                        decision_rationale="Укажите неотрицательный бюджет.",
                        issues=["INVALID_DATES_OR_BUDGET"],
                    ), None
            constraints = TripConstraints.model_validate(effective)
            result = self.planner.plan(
                group_id,
                constraints,
                budget_delta_rub=budget_delta,
                prefer_cheapest=understanding.intent == "cheaper",
            )
            if "INVALID_DATES_OR_BUDGET" in result.issues:
                # Reject the entire update. An already corrupt legacy interval must not persist.
                if (
                    previous
                    and previous.get("start_date")
                    and previous.get("end_date")
                    and previous["start_date"] >= previous["end_date"]
                ):
                    return result, {k: v for k, v in previous.items() if k not in _DATE_FIELDS}
                return result, None
            stored = constraints.model_dump(
                mode="json",
                exclude_unset=True,
                exclude={"package_requested", "reject_if_impossible", "confirmation_requested"},
            )
            pending = set()
            if "INVENTORY_DATES_UNAVAILABLE" in result.issues:
                pending.update(_DATE_FIELDS)
            if "GROUP_SIZE_UNAVAILABLE" in result.issues:
                pending.add("group_size")
            if pending:
                stored["_pending"] = {k: stored.pop(k) for k in pending if k in stored}
            return result, stored
        except GroupNotFoundError:
            return TripResult(
                outcome_type="clarification",
                group_id=group_id,
                decision_rationale=(
                    f"Группа {group_id} не найдена. Выберите группу из доступного списка."
                ),
                issues=["UNKNOWN_GROUP"],
            ), None
