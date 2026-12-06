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
