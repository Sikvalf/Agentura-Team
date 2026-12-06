"""Application boundary for MIPT requests; no LLM is required for this baseline."""

from __future__ import annotations

from pathlib import Path

from agent.domain.mipt_models import InfoResult, TripConstraints, TripResult, Understanding
from agent.domain.mipt_planning import MiptPlanner
from agent.domain.mipt_rag import TravelRulesRAG
from agent.domain.mipt_understanding import parse_user_request
from agent.integrations.mipt_sqlite import GroupNotFoundError, MiptRepository

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DATABASE = PROJECT_ROOT / "data" / "mipt" / "travelers.sqlite"
DEFAULT_DOCUMENTS = PROJECT_ROOT / "data" / "mipt" / "documents"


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
        result, _ = self.execute(user_request, parse_user_request(user_request, group_id))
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
        if understanding.intent == "clarification" or not group_id:
            issue = "REQUEST_REQUIRES_CLARIFICATION" if group_id else "MISSING_TRIP_CONTEXT"
            if understanding.provider_unavailable:
                issue = "GIGACHAT_UNAVAILABLE"
            return TripResult(
                outcome_type="clarification",
                group_id=group_id,
                decision_rationale=" ".join(understanding.questions)
                or "Уточните группу, направление, даты и состав путешественников.",
                issues=[issue],
            ), None
        try:
            changes = understanding.constraints.model_dump(exclude_unset=True)
            effective = {**(previous or {}), **changes}
            if changes.get("end_date") and "nights" not in changes:
                effective.pop("nights", None)
            if changes.get("nights") and "end_date" not in changes:
                effective.pop("end_date", None)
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
            result = self.planner.plan(group_id, constraints, budget_delta_rub=budget_delta)
            stored = constraints.model_dump(
                mode="json",
                exclude_unset=True,
                exclude={"package_requested", "reject_if_impossible", "confirmation_requested"},
            )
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
