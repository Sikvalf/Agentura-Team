import asyncio
import json
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from agent.application.mipt_service import MiptTravelService
from agent.config import Settings
from agent.integrations import gigachat
from agent.main import create_app
from agent.persistence.accounts import SESSION_COOKIE, Accounts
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


def test_account_profile_and_private_history_across_browser_sessions(client):
    auth = "/api/v1/auth"
    profile = "/api/v1/profile"
    password = "same long password for two travelers"
    first = {"email": "One@Example.test", "password": password, "display_name": "Анна"}
    second = {**first, "email": "two@example.test"}
    registration = client.post(f"{auth}/register", json=first)
    assert registration.status_code == 201, registration.text
    assert registration.json()["user"]["email"] == "one@example.test"
    assert set(registration.json()["user"]) == {
        "id",
        "email",
        "display_name",
        "default_group_id",
        "role",
    }
    cookie = registration.headers.get_list("set-cookie")[0]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert registration.headers["cache-control"] == "no-store"

    assert (
        client.put(profile, json={"display_name": "Анна", "default_group_id": "G-9999"}).status_code
        == 404
    )
    assert (
        client.put(
            profile, json={"display_name": "Анна", "default_group_id": "G-0002", "role": "admin"}
        ).status_code
        == 422
    )
    assert (
        client.put(profile, json={"display_name": "Анна", "default_group_id": "G-0002"}).status_code
        == 200
    )
    trip = create_session(client)
    trip_id = trip["session"]["id"]
    assert trip["group_id"] == "G-0002"
    assert post(client, "/api/v1/sessions", {"group_id": None}).json()["group_id"] is None
    assert client.get("/api/v1/admin/diagnostics").status_code == 403

    old_token = client.cookies[SESSION_COOKIE]
    assert (
        client.post(f"{auth}/logout", headers={"Origin": "https://other.example"}).status_code
        == 403
    )
    assert client.post(f"{auth}/logout").status_code == 204
    client.cookies.clear()
    assert client.get(f"/api/v1/sessions/{trip_id}").status_code == 404
    assert client.get("/api/v1/admin/diagnostics").status_code == 401
    assert client.post(f"{auth}/register", json=second).status_code == 201
    assert client.get(f"/api/v1/sessions/{trip_id}").status_code == 404

    store = client.app.state.runtime.store
    with sqlite3.connect(store.path) as db:
        salts = db.execute("SELECT password_salt, password_hash FROM accounts").fetchall()
        digest, expires_at = db.execute(
            "SELECT digest, expires_at FROM account_sessions"
        ).fetchone()
    assert len({row[0] for row in salts}) == len({row[1] for row in salts}) == 2
    assert all(len(salt) == 16 and len(digest) == 32 for salt, digest in salts)
    assert digest != client.cookies[SESSION_COOKIE].encode() and expires_at > time.time()

    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, old_token)
    assert client.get(f"{auth}/me").json()["user"] is None
    client.cookies.clear()
    assert (
        client.post(
            f"{auth}/login", json={"email": first["email"], "password": "wrong"}
        ).status_code
        == 401
    )
    assert (
        client.post(
            f"{auth}/login", json={"email": first["email"], "password": password}
        ).status_code
        == 200
    )
    assert client.cookies[SESSION_COOKIE] != old_token
    assert client.get(f"/api/v1/sessions/{trip_id}").status_code == 200
    assert client.get(f"{auth}/me").json()["user"]["default_group_id"] == "G-0002"

    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE account_sessions SET expires_at = ?", (int(time.time()) - 1,))
    assert client.get(f"/api/v1/sessions/{trip_id}").status_code == 401


def test_admin_diagnostics_and_optional_guest_access(client):
    runtime = client.app.state.runtime
    runtime.settings.allow_guest_trips = False
    assert post(client, "/api/v1/sessions").status_code == 401
    assert client.get("/api/v1/auth/me").json()["guest_trips_enabled"] is False
    email = "operator@example.test"
    password = "operator passphrase"
    Accounts(runtime.store).register(email, password, "Оператор", role="admin")
    assert (
        client.post("/api/v1/auth/login", json={"email": email, "password": password}).status_code
        == 200
    )
    trip = create_session(client, "G-0001")["session"]["id"]
    run = send(client, trip, QA["Q-001"]["user_request"])
    wait_run(client, trip)
    response = client.get("/api/v1/admin/diagnostics")
    assert response.status_code == 200
    diagnostics = response.json()
    assert diagnostics["accounts"] == diagnostics["sessions"] == 1
    cost = diagnostics["run_costs"][0]
    assert cost["run_id"] == run["run_id"]
    assert cost["estimated_rub"] == cost["final_rub"] == "0"
    assert cost["model"] is None and cost["calls"] == 0
    recent = diagnostics["recent_sessions"][0]
    assert recent["session_id"] == trip
    assert recent["run_id"] == run["run_id"]
    assert recent["status"] == "completed"
    assert set(recent) == {"session_id", "run_id", "status", "group_id", "updated_at", "outcome"}
    assert email not in response.text and QA["Q-001"]["user_request"] not in response.text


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


def test_unknown_rate_stays_unknown_for_zero_tokens():
    from agent.persistence.run_costs import _rubles

    assert _rubles(0, None) is None
    assert _rubles(0, 0) == "0"


@pytest.mark.parametrize("missing_usage", [False, True])
def test_cost_forecast_and_retried_generation(client, monkeypatch, missing_usage):
    runtime = client.app.state.runtime
    runtime.engine.extractor = gigachat.GigaChatExtractor(
        "test", "GIGACHAT_API_PERS", "GigaChat-2-Max"
    )
    email, password = "metrics@example.test", "test passphrase for metrics"
    Accounts(runtime.store).register(email, password, "Оператор", role="admin")
    assert client.post("/api/v1/auth/login", json={"email": email, "password": password}).is_success
    sid = create_session(client, "G-0001")["session"]["id"]
    dispatched, release = threading.Event(), threading.Event()
    calls = []

    async def respond(request):
        if request.url.path.endswith("/oauth"):
            return httpx.Response(200, json={"access_token": "test-token"})
        calls.append(request.url.path)
        if len(calls) == 1:
            dispatched.set()
            assert await asyncio.to_thread(release.wait, 10)
            if missing_usage:
                raise httpx.ReadTimeout("timeout", request=request)
            return httpx.Response(
                200,
                json={
                    "usage": {"prompt_tokens": 70, "completion_tokens": 30, "total_tokens": 100},
                    "choices": [{"message": {"content": "invalid json"}}],
                },
            )
        return httpx.Response(
            200,
            json={
                "usage": {
                    "prompt_tokens": 60,
                    "completion_tokens": 40,
                    "total_tokens": 100,
                    "precached_prompt_tokens": 20,
                },
                "choices": [{"message": {"content": '{"intent":"planning","constraints":{}}'}}],
            },
        )

    original = httpx.AsyncClient
    monkeypatch.setattr(
        gigachat.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs),
    )
    prompt = "Подбери поездку."
    key = uuid.uuid4().hex
    run = send(client, sid, prompt, key=key)
    try:
        assert dispatched.wait(5)
        assert send(client, sid, prompt, key=key) == run
        (initial,) = client.get("/api/v1/admin/diagnostics").json()["run_costs"]
        assert initial["pending"] and initial["final_rub"] is None
        assert float(initial["estimated_rub"]) > 0 and initial["calls"] == 1
        assert "estimated_rub" not in client.get(f"/api/v1/sessions/{sid}").text
    finally:
        release.set()
    assert wait_run(client, sid)["active_run"]["status"] == "completed"
    (row,) = client.get("/api/v1/admin/diagnostics").json()["run_costs"]
    assert row["estimated_rub"] == initial["estimated_rub"]
    assert len(calls) == row["calls"] == 2
    assert not row["pending"]
    assert row["reported_calls"] == (1 if missing_usage else 2)
    assert row["known_tokens"] == (100 if missing_usage else 200)
    assert row["known_rub"] == ("0.065000" if missing_usage else "0.130000")
    assert row["final_rub"] == (None if missing_usage else "0.130000")


def test_unavailable_trip_and_explicit_recovery(client):
    sid = create_session(client, "G-0001")["session"]["id"]

    def ask(text):
        send(client, sid, text)
        return wait_run(client, sid)["result"]

    assert ask("140к")["budget_rub"] == 140000
    result = ask("Стамбул, 10.05.2026 5 человек")
    assert result["issues"] == ["INVENTORY_DATES_UNAVAILABLE", "GROUP_SIZE_UNAVAILABLE"]
    assert result["end_date"] == "2026-05-15"
    for fact in ("10.07.2026", "15.07.2026", "участников — 3", "5 чел.", "Даты и состав группы"):
        assert fact in result["decision_rationale"]
    assert result["estimated_total_price_rub"] is None
    assert ask("2026-02-10 — 2026-07-15")["issues"] == result["issues"]
    assert ask("2026-07-10 — 2026-07-15")["issues"] == ["GROUP_SIZE_UNAVAILABLE"]
    update = ask("150000")
    assert update["issues"] == ["GROUP_SIZE_UNAVAILABLE"]
    assert "150 000 ₽" in update["decision_rationale"]
    recovered = ask("Даты и состав группы")
    assert recovered["outcome_type"] == "recommendation"
    assert recovered["budget_rub"] == 150000
    assert recovered["start_date"] == "2026-07-10"


def test_reversed_dates_do_not_poison_next_turn(client):
    sid = create_session(client, "G-0001")["session"]["id"]
    send(client, sid, "2027-02-10 — 2026-07-15")
    result = wait_run(client, sid)["result"]
    assert "возвращения" in result["decision_rationale"]
    assert "бюджет" not in result["decision_rationale"]
    send(client, sid, "140000")
    assert wait_run(client, sid)["result"]["outcome_type"] == "recommendation"


def test_catalog_followups_keep_the_trip_separate_from_questions(client):
    sid = create_session(client, "G-0001")["session"]["id"]
    runtime = client.app.state.runtime

    def ask(text):
        send(client, sid, text)
        return wait_run(client, sid)["result"]

    assert ask("В Стамбул на 5 ночей, бюджет 180000")["outcome_type"] == "recommendation"
    original = runtime.snapshot(sid)["trip_constraints"]
    for text in ("Прямой есть?", "А без пересадок?"):
        assert "все рейсы с пересадкой" in ask(text)["answer"]
        assert runtime.snapshot(sid)["trip_constraints"] == original
    blocked = ask("Хочу прямой перелет, бюджет 300000")
    assert "NO_DIRECT_FLIGHT" in blocked["issues"]
    assert "Увеличение бюджета не поможет" in blocked["decision_rationale"]
    assert "Какой новый бюджет" in ask("Бюджет")["decision_rationale"]
    assert ask("Изменить бюджет на 310000 рублей")["budget_rub"] == 310000
    assert "NO_DIRECT_FLIGHT" in ask("310000")["issues"]
    result = ask("Пересадки допустимы.")
    assert result["outcome_type"] == "recommendation"
    lower = ask("А подешевле?")
    assert lower["estimated_total_price_rub"] <= result["estimated_total_price_rub"]
    assert "Бронирование не выполнялось" in ask("Да, подходит")["answer"]


def test_context_passed_to_gigachat_is_scoped_to_the_group(client, monkeypatch):
    runtime = client.app.state.runtime
    extractor = gigachat.GigaChatExtractor("test", "GIGACHAT_API_PERS", "test-model")
    runtime.engine.extractor = extractor
    inputs = []

    async def request(client, text, usage):
        inputs.append(text)
        if len(inputs) == 1:
            return gigachat.RequestExtraction(intent="planning", constraints={"budget_rub": 210000})
        if len(inputs) == 2:
            return gigachat.RequestExtraction(
                intent="replanning",
                constraints={"budget_rub": 210000, "baggage_required": True},
                budget_delta_rub=-10000,
            )
        return gigachat.RequestExtraction(intent="info")

    monkeypatch.setattr(extractor, "_request_extraction", request)
    sid = create_session(client, "G-0002")["session"]["id"]
    send(client, sid, "Бюджет 210000 рублей")
    previous = wait_run(client, sid)["result"]
    send(client, sid, "Уменьши бюджет на 10 тысяч")
    assert wait_run(client, sid)["result"]["budget_rub"] == 200000
    assert runtime.snapshot(sid)["trip_constraints"] == {"budget_rub": 200000}
    envelope = json.loads(inputs[1])
    assert envelope["message"] == "Уменьши бюджет на 10 тысяч"
    ctx = envelope["context"]
    assert ctx["current_constraints"] == {"budget_rub": 210000}
    assert ctx["last_outcome"] == previous["outcome_type"]
    assert ctx["last_agent_message"] == previous["decision_rationale"]
    assert ctx["last_user_message"] == inputs[0]
    send(client, sid, "Что считается ночным прилётом?", group_id="G-0001")
    assert wait_run(client, sid)["result"]["outcome_type"] == "info"
    assert inputs[2] == "Что считается ночным прилётом?"


def test_local_follow_up_skips_gigachat_and_forecast(client, monkeypatch):
    runtime = client.app.state.runtime
    extractor = gigachat.GigaChatExtractor("test", "GIGACHAT_API_PERS", "test-model")
    runtime.engine.extractor = extractor

    async def unexpected_request(*args):
        pytest.fail("A locally resolved follow-up must not call GigaChat")

    monkeypatch.setattr(extractor, "_request_extraction", unexpected_request)
    sid = create_session(client, "G-0002")["session"]["id"]
    run = send(client, sid, "А если увеличить на 20 тысяч?")
    assert wait_run(client, sid)["result"]["budget_rub"] == 240000
    with closing(runtime.store.connect()) as db:
        row = db.execute(
            "SELECT model, estimated_tokens FROM run_costs WHERE run_id=?", (run["run_id"],)
        ).fetchone()
        assert tuple(row) == (None, 0)


def test_policy_questions_do_not_change_user_constraints_in_baseline(client):
    sid = create_session(client, "G-0002")["session"]["id"]
    runtime = client.app.state.runtime
    send(client, sid, "Хочу прямой рейс, бюджет 220к")
    wait_run(client, sid)
    for question in (
        "Пересадки допустимы?",
        "Можно ли бесплатно отменить отель после бронирования?",
    ):
        send(client, sid, question)
        assert wait_run(client, sid)["result"]["outcome_type"] == "info"
        assert runtime.snapshot(sid)["trip_constraints"] == {
            "direct_only": True,
            "budget_rub": 220000,
        }
    send(client, sid, "Уменьши бюджет на 25 тысяч")
    result = wait_run(client, sid)["result"]
    assert result["budget_rub"] == 195000
    assert result["recommended_flight_id"] == "FL-205"
    assert result["budget_condition"] == {"minimum_budget_rub": 202680, "increase_rub": 7680}


def test_direct_offer_query_is_read_only_even_when_available(client):
    sid = create_session(client, "G-0002")["session"]["id"]
    runtime = client.app.state.runtime
    send(client, sid, "Бюджет до 240000 рублей")
    wait_run(client, sid)
    before = runtime.snapshot(sid)["trip_constraints"]
    send(client, sid, "Есть ли прямые рейсы?")
    direct = wait_run(client, sid)["result"]
    assert direct["recommended_flight_id"] == "FL-205"
    assert runtime.snapshot(sid)["trip_constraints"] == before
    send(client, sid, "А если увеличить на 20 тысяч?")
    assert wait_run(client, sid)["result"]["budget_rub"] == 260000
