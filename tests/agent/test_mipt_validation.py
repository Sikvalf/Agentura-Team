from pathlib import Path

import pytest

from agent.application.mipt_service import MiptTravelService
from agent.domain.mipt_models import RequestExtraction
from agent.domain.mipt_validation import validate_extraction
from scripts.import_mipt_data import import_mipt_data


def validate(text, intent="planning", delta=None, **fields):
    extraction = RequestExtraction(intent=intent, constraints=fields, budget_delta_rub=delta)
    return validate_extraction(text, "G-0001", extraction)


def test_release_only_the_named_constraint(tmp_path):
    text = "Теперь багаж не нужен"
    request = validate(text, intent="replanning", baggage_required=False, direct_only=False)
    assert request.constraints.model_dump(exclude_unset=True) == {"baggage_required": False}
    root = Path(__file__).resolve().parents[2] / "data/mipt"
    service = MiptTravelService(import_mipt_data(root / "travelers", tmp_path / "test.sqlite"))
    _, state = service.execute(text, request, {"baggage_required": True, "direct_only": True})
    assert state == {"baggage_required": False, "direct_only": True}


@pytest.mark.parametrize(
    "text,amount",
    [
        ("Бюджет сто пятьдесят тысяч рублей", 150000),
        ("Бюджет 150 тысяч, хотя нет, 180 тысяч", 180000),
        ("Не дороже 120 000 рублей", 120000),
    ],
)
def test_supported_amount(text, amount):
    u = validate(text, budget_rub=amount)
    assert u.intent == "planning"
    assert u.constraints.budget_rub == amount


@pytest.mark.parametrize(
    "text,amount",
    [
        ("На 5 ночей", 5),
        ("Ребёнку 6 лет", 6),
        ("Отель 4 звезды", 4),
        ("Бюджет 120 тысяч или 180 тысяч", 180000),
        ("Бюджет 150 тысяч, хотя нет, 180 тысяч", 150000),
    ],
)
def test_unverified_budget_requires_clarification(text, amount):
    u = validate(text, budget_rub=amount)
    assert u.intent == "clarification"
    assert u.constraints.budget_rub is None


def test_wrong_delta_sign_is_not_applied():
    assert validate("Уменьши бюджет на 30 тысяч", delta=30000).intent == "clarification"


def test_invalid_duration_and_unsupported_time():
    assert validate("На 0 ночей", nights=1).intent == "clarification"
    u = validate("Прилёт строго до 23:00", intent="info", destination="те же")
    assert u.intent == "clarification"
    assert "время" in u.questions[0]


def test_policy_question_and_update_have_different_effects():
    assert validate("Пересадки допустимы?", intent="info").intent == "info"
    update = validate("Пересадки допустимы.", intent="info")
    assert update.intent == "replanning"
    assert update.constraints.model_dump(exclude_unset=True) == {"direct_only": False}


def test_specific_trip_is_not_a_general_policy_question():
    u = validate(
        "Нужна поездка на Пхукет с визовым риском, что предложишь?",
        intent="info",
        destination="HKT",
    )
    assert u.intent == "planning"
    assert u.constraints.destination == "HKT"


def test_explicit_cancellation_requirement_cannot_be_dropped():
    u = validate("Нужна бесплатная отмена.", free_cancellation_required=False)
    assert u.constraints.free_cancellation_required is True


@pytest.mark.parametrize(
    "text,patch",
    [
        ("Перенеси на 2027-02-30", {}),
        ("С 10 по 13 июля 2027 года", {"start_date": "2027-07-11", "end_date": "2027-07-13"}),
        ("Добавился ребёнок 6 лет", {"added_child_age": 8}),
        ("Не хочу в Стамбул, хочу в Анталью", {"destination": "IST"}),
        ("Бюджет 150 евро", {"budget_rub": 150}),
        ("Только отель 4*", {"min_stars": 3}),
    ],
)
def test_unresolved_constraints_do_not_reach_planner(text, patch):
    assert validate(text, **patch).intent == "clarification"


@pytest.mark.parametrize(
    "text", ["Не нужен прямой рейс", "Прямой рейс не нужен", "Не только прямые рейсы"]
)
def test_negative_constraint_is_not_forced_back_on(text):
    u = validate(text, intent="replanning", direct_only=False)
    assert u.constraints.model_dump(exclude_unset=True) == {"direct_only": False}
