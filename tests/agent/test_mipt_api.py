import json
import sqlite3
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent.application.mipt_service import MiptTravelService
from agent.config import Settings
from agent.main import create_app
from scripts.import_mipt_data import import_mipt_data
from scripts.run_mipt_qa import DEFAULT_DIALOGUES, load_cases

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = PROJECT_ROOT / "data" / "mipt"
QA = {
    item["case_id"]: item
    for item in (
        json.loads(line)
        for line in (DATA_ROOT / "qa" / "qa.jsonl").read_text(encoding="utf-8").splitlines()
    )
}


@pytest.fixture
def client(tmp_path):
    database = import_mipt_data(DATA_ROOT / "travelers", tmp_path / "mipt.sqlite")
    settings = Settings(
        mipt_understanding_mode="baseline",
        agent_db_path=str(tmp_path / "agent.sqlite3"),
        agent_checkpoint_path=str(tmp_path / "checkpoints.sqlite3"),
        mipt_database_path=str(database),
        mipt_documents_dir=str(DATA_ROOT / "documents"),
    )
    service = MiptTravelService(database, DATA_ROOT / "documents")
    with TestClient(create_app(settings, service=service)) as test_client:
        test_client.checkpoint_path = tmp_path / "checkpoints.sqlite3"
        yield test_client


def post(client, url, body=None, key=None):
    return client.post(
        url,
        json=body,
        headers={"Idempotency-Key": key or uuid.uuid4().hex},
    )


def create_session(client, group_id=None):
    response = post(client, "/api/v1/sessions", {"group_id": group_id} if group_id else None)
    assert response.status_code == 201, response.text
    return response.json()


def send(client, session_id, text, group_id=None, key=None):
    body = {"text": text}
    if group_id:
        body["group_id"] = group_id
    response = post(client, f"/api/v1/sessions/{session_id}/messages", body, key)
    assert response.status_code == 202, response.text
    return response.json()


def wait_run(client, session_id):
    for _ in range(200):
        response = client.get(f"/api/v1/sessions/{session_id}")
        assert response.status_code == 200, response.text
        state = response.json()
        if not state["active_run"] or state["active_run"]["status"] not in ("queued", "running"):
            return state
        time.sleep(0.01)
    raise AssertionError("Run did not finish")


def test_recommendation_via_api_persists_result_and_checkpoint(client):
    case = QA["Q-001"]
    created = create_session(client, case["group_id"])
    session_id = created["session"]["id"]
    assert client.get("/health").json() == {"status": "ok"}
    meta = client.get("/api/v1/meta").json()
    assert meta["services"] == ["flights", "hotels", "tours"]
    assert meta["planning_mode"] == "deterministic"

    send(client, session_id, case["user_request"])
    state = wait_run(client, session_id)
    assert state["active_run"]["status"] == "completed", state
    assert state["result"]["outcome_type"] == "recommendation"
    assert state["result"]["recommended_flight_id"] == "FL-102"
    assert state["result"]["recommended_hotel_id"] == "HT-045"
    assert state["result"]["estimated_total_price_rub"] == 130500
    assert len(state["messages"]) == 2

    with sqlite3.connect(client.checkpoint_path) as db:
        assert db.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0] >= 3


def test_info_and_missing_context_work_without_group_or_llm(client):
    info_session = create_session(client)
    info_case = QA["Q-007"]
    send(client, info_session["session"]["id"], info_case["user_request"])
    info_state = wait_run(client, info_session["session"]["id"])
    assert info_state["result"]["outcome_type"] == "info"
    assert info_state["result"]["sources"]
    assert info_state["result"]["sources"][0]["document"] == "01_booking_rules.md"

    clarification_session = create_session(client)
    clarification_case = QA["Q-013"]
    send(client, clarification_session["session"]["id"], clarification_case["user_request"])
    clarification_state = wait_run(client, clarification_session["session"]["id"])
    assert clarification_state["result"]["outcome_type"] == "clarification"
    assert clarification_state["result"]["issues"] == ["MISSING_TRIP_CONTEXT"]


def test_replanning_keeps_group_and_replaces_latest_result(client):
    initial = create_session(client, "G-0002")
    session_id = initial["session"]["id"]
    send(client, session_id, QA["Q-002"]["user_request"])
    first = wait_run(client, session_id)
    assert first["result"]["recommended_tour_id"] == "TR-020"

    send(client, session_id, QA["Q-020"]["user_request"])
    second = wait_run(client, session_id)
    assert second["group_id"] == "G-0002"
    assert second["result"]["recommended_hotel_id"] == "HT-101"
    assert second["result"]["recommended_tour_id"] is None
    assert len(second["results"]) == 2
    assert len(second["messages"]) == 4


def test_idempotency_does_not_duplicate_user_message_or_run(client):
    session_id = create_session(client, "G-0001")["session"]["id"]
    key = uuid.uuid4().hex
    first = send(client, session_id, QA["Q-001"]["user_request"], key=key)
    duplicate = post(
        client,
        f"/api/v1/sessions/{session_id}/messages",
        {"text": QA["Q-001"]["user_request"]},
        key,
    )
    assert duplicate.status_code == 202
    assert duplicate.json() == first
    state = wait_run(client, session_id)
    assert len(state["messages"]) == 2

    conflict = post(
        client,
        f"/api/v1/sessions/{session_id}/messages",
        {"text": "Другой запрос"},
        key,
    )
    assert conflict.status_code == 409


def test_risky_confirmation_stays_escalation_and_old_routes_are_gone(client):
    session_id = create_session(client, "G-0006")["session"]["id"]
    send(client, session_id, QA["Q-010"]["user_request"])
    state = wait_run(client, session_id)
    assert state["result"]["outcome_type"] == "escalation"
    assert state["result"]["requires_manual_review"]
    assert state["result"]["recommended_flight_id"] is None
    assert post(client, f"/api/v1/sessions/{session_id}/orders", {}).status_code == 404
    assert post(client, f"/api/v1/sessions/{session_id}/searches", {}).status_code == 404


DIALOGUES = load_cases(DEFAULT_DIALOGUES)


@pytest.mark.parametrize(
    "dialogue",
    [case for case in DIALOGUES if not case.get("requires_llm")],
    ids=lambda case: case["case_id"],
)
def test_plans_preserve_dialogue_constraints(client, dialogue):
    session_id = create_session(client, dialogue["group_id"])["session"]["id"]
    for turn in dialogue["turns"]:
        send(client, session_id, turn["text"])
        result = wait_run(client, session_id)["result"]
        assert {key: result.get(key) for key in turn["expect"]} == turn["expect"]


def test_changing_group_clears_old_request_constraints(client):
    session_id = create_session(client, "G-0001")["session"]["id"]
    send(client, session_id, "Нужен только прямой рейс.", group_id="G-0001")
    assert wait_run(client, session_id)["result"]["outcome_type"] == "clarification"

    response = client.patch(
        f"/api/v1/sessions/{session_id}/group",
        json={"group_id": "G-0004"},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    )
    assert response.status_code == 200
    send(client, session_id, "Теперь бюджет до 130000 рублей.")
    state = wait_run(client, session_id)
    assert state["result"]["outcome_type"] == "recommendation"
    assert state["result"]["recommended_flight_id"] == "FL-412"


def test_q003_returns_a_conditional_plan_and_keeps_the_limit_until_increased(client):
    session_id = create_session(client, QA["Q-003"]["group_id"])["session"]["id"]
    send(client, session_id, QA["Q-003"]["user_request"])
    over_budget = wait_run(client, session_id)["result"]
    assert over_budget["outcome_type"] == "recommendation"
    assert over_budget["budget_rub"] == 120000
    assert over_budget["recommended_flight_id"] == QA["Q-003"]["expected_entities"]["flight_id"]
    assert over_budget["recommended_hotel_id"] == QA["Q-003"]["expected_entities"]["hotel_id"]
    assert over_budget["budget_condition"] == {"minimum_budget_rub": 128005, "increase_rub": 8005}
    assert "8005 ₽" in over_budget["decision_rationale"]

    send(client, session_id, "Подтверди этот вариант.")
    without_new_limit = wait_run(client, session_id)["result"]
    assert without_new_limit["budget_rub"] == 120000
    assert without_new_limit["outcome_type"] == "clarification"

    send(client, session_id, "Теперь бюджет до 128005 рублей.")
    result = wait_run(client, session_id)["result"]
    assert result["outcome_type"] == "recommendation"
    assert result["estimated_total_price_rub"] == 128005
    assert result["budget_rub"] == 128005
    assert result["budget_condition"] is None
    assert result["recommended_flight_id"] == QA["Q-003"]["expected_entities"]["flight_id"]
    assert result["recommended_hotel_id"] == QA["Q-003"]["expected_entities"]["hotel_id"]
