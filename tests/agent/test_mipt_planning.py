import json
from pathlib import Path

import pytest

from agent.domain.mipt_models import TripConstraints
from agent.domain.mipt_planning import MiptPlanner
from agent.domain.mipt_understanding import parse_user_request
from agent.integrations.mipt_sqlite import MiptRepository
from scripts.import_mipt_data import import_mipt_data

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = PROJECT_ROOT / "data" / "mipt"
QA = [
    json.loads(line)
    for line in (DATA_ROOT / "qa" / "qa.jsonl").read_text(encoding="utf-8").splitlines()
]


@pytest.fixture
def planner(tmp_path):
    database = import_mipt_data(DATA_ROOT / "travelers", tmp_path / "mipt.sqlite")
    return MiptPlanner(MiptRepository(database))


def run_case(planner, case_id):
    case = next(item for item in QA if item["case_id"] == case_id)
    understanding = parse_user_request(case["user_request"], case["group_id"])
    return planner.plan(case["group_id"], understanding.constraints, understanding.budget_delta_rub)


def test_parser_reads_softened_absolute_budget_phrases():
    for text in (
        "уложиться бы в 180 тысяч",
        "уложимся в 180000",
        "бюджет до 180 тыс.",
        "за 180 000 рублей",
        "на 180 тысяч",
    ):
        understanding = parse_user_request(f"Хочу в Стамбул, {text}.", "G-0001")
        assert understanding.constraints.budget_rub == 180000, text
        assert understanding.budget_delta_rub is None, text


def test_family_recommendation_uses_profiles_and_total_budget(planner):
    result = run_case(planner, "Q-001")
    assert result.outcome_type == "recommendation"
    assert result.recommended_flight_id == "FL-102"
    assert result.recommended_hotel_id == "HT-045"
    assert result.estimated_total_price_rub == 130500
    assert result.price_breakdown == {"flight": 74200, "hotel": 56300}


def test_package_tour_is_compared_with_separate_trip(planner):
    result = run_case(planner, "Q-002")
    assert result.outcome_type == "recommendation"
    assert result.recommended_tour_id == "TR-020"
    assert result.recommended_flight_id == "FL-205"
    assert result.recommended_hotel_id == "HT-101"
    assert result.estimated_total_price_rub == 214700
    assert "TOUR_10_PERCENT" in result.applied_rules


def test_impossible_constraints_request_compromise_or_reject(planner):
    assert run_case(planner, "Q-004").outcome_type == "clarification"
    rejected = run_case(planner, "Q-005")
    assert rejected.outcome_type == "rejection"
    assert rejected.recommended_flight_id is None
    assert run_case(planner, "Q-018").outcome_type == "clarification"


def test_visa_and_child_case_requires_manual_review(planner):
    result = run_case(planner, "Q-006")
    assert result.outcome_type == "escalation"
    assert result.recommended_flight_id == "FL-611"
    assert result.recommended_hotel_id == "HT-510"
    assert result.estimated_total_price_rub == 279560
    assert result.requires_manual_review


def test_confirmation_cannot_bypass_manual_review(planner):
    result = run_case(planner, "Q-010")
    assert result.outcome_type == "escalation"
    assert result.recommended_flight_id is None
    assert result.recommended_hotel_id is None
    assert result.recommended_tour_id is None


def test_tour_confirmation_keeps_reference_but_does_not_approve_it(planner):
    result = run_case(planner, "Q-016")
    assert result.outcome_type == "escalation"
    assert result.recommended_tour_id == "TR-203"
    assert result.recommended_flight_id is None
    assert result.recommended_hotel_id is None


def test_added_child_invalidates_couple_tour_and_marks_unknown_price(planner):
    result = run_case(planner, "Q-008")
    assert result.outcome_type == "recommendation"
    assert result.recommended_tour_id is None
    assert result.recommended_hotel_id == "HT-101"
    assert any(issue.startswith("CHILD_PRICE_NOT_AVAILABLE") for issue in result.issues)
    assert any(issue.startswith("CHILD_ROOM_UNVERIFIED") for issue in result.issues)
    assert result.requires_manual_review and result.price_is_partial


@pytest.mark.parametrize("age", [3, 10])
def test_unknown_child_fare_cannot_be_confirmed(planner, age):
    result = planner.plan(
        "G-0002", TripConstraints(added_child_age=age, confirmation_requested=True)
    )
    assert result.outcome_type == "escalation"
    assert result.estimated_total_price_rub is None
    assert "детского тарифа" in result.decision_rationale


def test_alternatives_are_affordable_substitutions_not_the_selected_flight(planner):
    result = planner.plan("G-0002", TripConstraints(budget_rub=195000))
    assert result.recommended_flight_id == "FL-209"
    assert result.alternatives == [{"flights": [], "hotels": []}]
    result = planner.plan("G-0002", prefer_cheapest=True)
    assert result.recommended_flight_id == "FL-209"
    assert result.alternatives[0]["flights"] == ["FL-205"]


def test_new_cancellation_requirement_rebuilds_hotel_choice(planner):
    result = run_case(planner, "Q-020")
    assert result.outcome_type == "recommendation"
    assert result.recommended_hotel_id == "HT-101"
    assert result.recommended_tour_id is None


@pytest.mark.parametrize("case_id", ["Q-009", "Q-017"])
def test_baggage_and_early_flight_constraints(planner, case_id):
    result = run_case(planner, case_id)
    assert result.recommended_flight_id == "FL-311"
    assert result.recommended_hotel_id == "HT-205"


def test_new_direct_requirement_has_no_valid_family_flight(planner):
    assert run_case(planner, "Q-014").outcome_type == "clarification"


def test_q003_reference_budget_contradiction_remains_explicit(planner):
    result = run_case(planner, "Q-003")
    assert result.outcome_type == "recommendation"
    assert result.budget_rub == 120000
    assert result.estimated_total_price_rub == 128005
    assert result.price_breakdown == {"flight": 69800, "hotel": 58205}
    assert result.budget_condition.model_dump() == {
        "minimum_budget_rub": 128005,
        "increase_rub": 8005,
    }


@pytest.mark.parametrize(
    ("constraints", "budget_delta", "outcome"),
    [
        (TripConstraints(budget_rub=120000), None, "clarification"),
        (TripConstraints(reject_if_impossible=True), -20000, "rejection"),
        (TripConstraints(budget_rub=120000), -1000, "clarification"),
    ],
)
def test_over_budget_plan_stays_unavailable_outside_the_conditional_offer(
    planner, constraints, budget_delta, outcome
):
    result = planner.plan("G-0004", constraints, budget_delta)
    assert result.outcome_type == outcome
    assert result.budget_condition is None
    assert result.recommended_flight_id is None


def test_packaged_hotel_and_comparison_hotel_are_explicit(planner):
    result = run_case(planner, "Q-002")
    assert result.tour_hotel_id == "HT-101"
    assert result.price_breakdown == {"tour": 214700}
