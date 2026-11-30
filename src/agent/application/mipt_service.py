"""Application boundary for MIPT requests; no LLM is required for this baseline."""

from __future__ import annotations

from pathlib import Path

from agent.domain.mipt_models import InfoResult, TripResult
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
        understanding = parse_user_request(user_request, group_id)
        if understanding.intent == "info":
            return self.rules.answer(user_request)
        if understanding.intent == "clarification" or not group_id:
            return TripResult(
                outcome_type="clarification",
                group_id=group_id,
                decision_rationale=" ".join(understanding.questions)
                or "Уточните группу, направление, даты и состав путешественников.",
                issues=["MISSING_TRIP_CONTEXT"],
            )
        try:
            return self.planner.plan(
                group_id,
                overrides=understanding.constraints,
                budget_delta_rub=understanding.budget_delta_rub,
            )
        except GroupNotFoundError:
            return TripResult(
                outcome_type="clarification",
                group_id=group_id,
                decision_rationale=(
                    f"Группа {group_id} не найдена. Выберите группу из доступного списка."
                ),
                issues=["UNKNOWN_GROUP"],
            )
