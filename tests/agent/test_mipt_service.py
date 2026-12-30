import json
from pathlib import Path

import pytest

from agent.application.mipt_service import MiptTravelService
from scripts.import_mipt_data import import_mipt_data
from scripts.run_mipt_qa import evaluate_cases

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = PROJECT_ROOT / "data" / "mipt"
QA = [
    json.loads(line)
    for line in (DATA_ROOT / "qa" / "qa.jsonl").read_text(encoding="utf-8").splitlines()
]


@pytest.fixture
def service(tmp_path):
    database = import_mipt_data(DATA_ROOT / "travelers", tmp_path / "mipt.sqlite")
    return MiptTravelService(database, DATA_ROOT / "documents")


def test_provider_outage_degrades_to_baseline_planning(service):
    from agent.domain.mipt_models import Understanding

    understanding = Understanding(group_id="G-0001", intent="planning", provider_unavailable=True)
    result, _ = service.execute("Подбери поездку.", understanding)
    assert result.outcome_type == "recommendation"

    outage = Understanding(group_id="G-0001", intent="clarification", provider_unavailable=True)
    result, _ = service.execute("Непонятный запрос.", outage)
    assert result.outcome_type == "clarification"
    assert result.issues == ["GIGACHAT_UNAVAILABLE"]


def test_missing_group_and_unknown_group_are_clarifications(service):
    missing = service.handle("Хочу в отпуск в июле, подберите хороший вариант.")
    assert missing.outcome_type == "clarification"
    assert missing.issues == ["MISSING_TRIP_CONTEXT"]

    unknown = service.handle("Подбери поездку", "G-UNKNOWN")
    assert unknown.outcome_type == "clarification"
    assert unknown.issues == ["UNKNOWN_GROUP"]


def test_all_twenty_cases_match_the_unchanged_teaching_reference(service):
    report = evaluate_cases(service, QA)
    assert report["total_cases"] == 20
    assert report["outcomes"]["matched"] == 20
    assert report["entities"]["matched"] == report["entities"]["total"] == 9
    assert report["outcomes"]["excluding_known_data_issues"] == {
        "total": 19,
        "matched": 19,
        "accuracy": 1.0,
    }
    assert report["entities"]["excluding_known_data_issues"]["accuracy"] == 1.0
    unresolved = [
        row for row in report["cases"] if not (row["outcome_match"] and row["entity_match"])
    ]
    assert unresolved == []
    q003 = next(row for row in report["cases"] if row["case_id"] == "Q-003")
    assert q003["actual_outcome_type"] == "recommendation"
    assert q003["known_issue_safe"]
    assert q003["actual_entities"] == {"flight_id": "FL-412", "hotel_id": "HT-301", "tour_id": None}
    assert "128005" in q003["data_issue"]
    assert "120000" in q003["data_issue"]


def test_old_session_with_only_departure_keeps_profile_duration(service):
    from agent.domain.mipt_understanding import parse_user_request

    result, state = service.execute(
        "140000",
        parse_user_request("140000", "G-0001"),
        {"start_date": "2027-02-10", "budget_rub": 180000},
    )
    assert result.end_date.isoformat() == "2027-02-15"
    assert result.issues == ["INVENTORY_DATES_UNAVAILABLE"]
    assert state["budget_rub"] == 140000
    assert "start_date" not in state
    assert state["_pending"]["start_date"] == "2027-02-10"


def test_moving_a_range_preserves_duration(service):
    from agent.domain.mipt_understanding import parse_user_request

    result, _ = service.execute(
        "10.02.2027",
        parse_user_request("10.02.2027", "G-0001"),
        {"start_date": "2026-08-01", "end_date": "2026-08-08"},
    )
    assert result.end_date.isoformat() == "2027-02-17"


def test_confirming_profile_preserves_other_requirements(service):
    from agent.domain.mipt_understanding import parse_user_request

    text = "Даты и состав группы"
    result, state = service.execute(
        text,
        parse_user_request(text, "G-0001"),
        {"start_date": "2027-02-10", "budget_rub": 140000, "direct_only": True, "group_size": 5},
    )
    assert state == {"budget_rub": 140000, "direct_only": True}
    assert result.recommended_flight_id is None


@pytest.mark.parametrize("text", ["10.07.2026 — 15.07.2026, 3 человека", "Нас 3", "группа из 3"])
def test_profile_party_size_is_allowed(service, text):
    assert service.handle(text, "G-0001").outcome_type == "recommendation"
