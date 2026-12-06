import json
from pathlib import Path

from agent.domain.mipt_rag import TravelRulesRAG
from agent.domain.mipt_understanding import parse_user_request

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = PROJECT_ROOT / "data" / "mipt"
QA = [
    json.loads(line)
    for line in (DATA_ROOT / "qa" / "qa.jsonl").read_text(encoding="utf-8").splitlines()
]
RAG = TravelRulesRAG(DATA_ROOT / "documents")


def answer_case(case_id):
    case = next(item for item in QA if item["case_id"] == case_id)
    return RAG.answer(case["user_request"])


def test_cancellation_answer_is_grounded_in_booking_rules():
    result = answer_case("Q-007")
    assert result.outcome_type == "info"
    assert "Бесплатная отмена" in result.answer
    assert "01_booking_rules.md" in {source.document for source in result.sources}


def test_night_arrival_answer_contains_definition_and_child_rule():
    result = answer_case("Q-012")
    assert "после 23:00" in result.answer
    assert "семей с детьми" in result.answer


def test_tour_answer_contains_ten_percent_rule_and_limits():
    result = answer_case("Q-019")
    assert "10%" in result.answer
    assert result.sources


def test_request_without_group_and_details_requests_clarification():
    case = next(item for item in QA if item["case_id"] == "Q-013")
    result = parse_user_request(case["user_request"], case["group_id"])
    assert result.intent == "clarification"
    assert result.questions
