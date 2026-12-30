"""Typed contracts for the MIPT travel-planning agent."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

OutcomeType = Literal["recommendation", "info", "clarification", "rejection", "escalation"]


class MiptModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TripConstraints(MiptModel):
    destination: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    nights: int | None = Field(default=None, ge=1)
    budget_rub: int | None = Field(default=None, ge=0)
    direct_only: bool = False
    min_stars: int | None = Field(default=None, ge=1, le=5)
    breakfast_required: bool = False
    free_cancellation_required: bool = False
    baggage_required: bool = False
    avoid_early_departure: bool = False
    avoid_night_arrival: bool = False
    group_size: int | None = Field(default=None, ge=1)
    added_child_age: int | None = Field(default=None, ge=0, le=17)
    package_allowed: bool = False
    package_requested: bool = False
    reject_if_impossible: bool = False
    confirmation_requested: bool = False


class BudgetCondition(MiptModel):
    minimum_budget_rub: int = Field(gt=0)
    increase_rub: int = Field(gt=0)


class TripResult(MiptModel):
    outcome_type: OutcomeType
    group_id: str | None = None
    destination: str | None = None
    recommended_flight_id: str | None = None
    recommended_hotel_id: str | None = None
    recommended_tour_id: str | None = None
    tour_hotel_id: str | None = None
    estimated_total_price_rub: int | None = None
    price_is_partial: bool = False
    start_date: date | None = None
    end_date: date | None = None
    budget_rub: int | None = None
    budget_condition: BudgetCondition | None = None
    decision_rationale: str
    issues: list[str] = Field(default_factory=list)
    applied_rules: list[str] = Field(default_factory=list)
    price_breakdown: dict[str, int] = Field(default_factory=dict)
    alternatives: list[dict[str, Any]] = Field(default_factory=list)
    requires_manual_review: bool = False


class RuleMatch(MiptModel):
    document: str
    section: str
    text: str
    score: int


class InfoResult(MiptModel):
    outcome_type: Literal["info"] = "info"
    answer: str
    sources: list[RuleMatch] = Field(default_factory=list)


class RequestExtraction(MiptModel):
    intent: Literal[
        "direct_flight_query", "info", "planning", "replanning", "confirmation", "clarification"
    ]
    constraints: TripConstraints = Field(default_factory=TripConstraints)
    budget_delta_rub: int | None = None
    questions: list[str] = Field(default_factory=list)


class Understanding(RequestExtraction):
    intent: Literal[
        "direct_flight_query",
        "info",
        "planning",
        "replanning",
        "confirmation",
        "clarification",
        "cheaper",
        "keep_offer",
    ]
    group_id: str | None = None
    provider_unavailable: bool = False


class MiptDecision(MiptModel):
    action: Literal["answer_catalog", "answer_info", "plan_trip", "request_clarification"]
    rationale: str
