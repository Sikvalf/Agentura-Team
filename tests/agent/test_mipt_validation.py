from pathlib import Path

import pytest

from agent.application.mipt_service import MiptTravelService
from agent.domain.mipt_models import RequestExtraction
from agent.domain.mipt_understanding import parse_user_request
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


@pytest.mark.parametrize("text", ["140к", "140k", "140000", "140 000", "140 тыс."])
def test_short_budget_reply(text):
    u = validate(text, intent="clarification")
    assert u.constraints.budget_rub == 140000


def test_preserve_explicit_departure_and_group_size():
    u = validate(
        "Стамбул, 10.05.2026 5 человек",
        destination="IST",
        start_date="2026-05-10",
        end_date="2026-07-15",
        nights=5,
    )
    assert u.constraints.model_dump(mode="json", exclude_unset=True) == {
        "destination": "IST",
        "start_date": "2026-05-10",
        "group_size": 5,
    }


def test_invalid_date_and_size():
    assert validate("31.02.2027").intent == "clarification"
    assert validate("Нас 0").intent == "clarification"
    assert (
        "group_size"
        not in validate("На 5 ночей", nights=5, group_size=5).constraints.model_fields_set
    )


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Добавился ребёнок 9 лет", {"added_child_age": 9}),
        ("Нас устроит отель четыре звезды и прямой рейс", {"min_stars": 4, "direct_only": True}),
        ("На 8 ночей с багажом", {"nights": 8, "baggage_required": True}),
        ("Лимит: 137 500 рублей", {"budget_rub": 137500}),
        ("Ищем вариант без вылетов до 07:00", {"avoid_early_departure": True}),
    ],
)
def test_supply_missing_values_without_model_defaults(text, expected):
    u = validate(text, confirmation_requested=False, reject_if_impossible=False)
    assert u.intent == "planning"
    assert u.constraints.model_dump(exclude_unset=True) == expected


def test_prefer_explicit_model_update_over_ambiguous_keywords():
    u = validate("Раньше нужен был прямой рейс, теперь можно с пересадкой", direct_only=False)
    assert u.constraints.model_dump(exclude_unset=True) == {"direct_only": False}
    assert not validate("Вместо 5* хочу апартаменты").constraints.model_fields_set


def test_relative_limit_keeps_sign_and_does_not_replace_total():
    u = validate("Вычти из бюджета 8 тысяч рублей", delta=-8000)
    assert u.budget_delta_rub == -8000
    assert u.constraints.budget_rub is None
    assert validate("Не увеличивай лимит на 30 тысяч", delta=30000).intent == "clarification"


def test_confirmation_is_distinct_from_policy():
    assert validate("Как оформить тур сейчас?", intent="info").intent == "info"
    u = validate("Забронируй тур на Пхукет", intent="info", destination="HKT")
    assert u.intent == "confirmation"
    assert u.constraints.confirmation_requested


@pytest.mark.parametrize(
    "text, patch, delta",
    [
        ("Уменьши бюджет на 20 тысяч", {}, -20000),
        ("Увеличь бюджет на 15к", {}, 15000),
        ("Бюджет до 150k", {"budget_rub": 150000}, None),
        ("У нас 180 тысяч рублей", {"budget_rub": 180000}, None),
        ("Отель не ниже 5*", {"min_stars": 5}, None),
        ("Добавился ребёнок 3 года", {"added_child_age": 3}, None),
        ("Теперь нас двое", {"group_size": 2}, None),
        (
            "С 10 июля 2027 по 15 июля 2027",
            {"start_date": "2027-07-10", "end_date": "2027-07-15"},
            None,
        ),
    ],
)
def test_explicit_fields_are_shared_by_baseline_and_model(text, patch, delta):
    for request in (parse_user_request(text, "G-0001"), validate(text)):
        assert request.intent in {"planning", "replanning"}
        assert request.constraints.model_dump(mode="json", exclude_unset=True) == patch
        assert request.budget_delta_rub == delta


@pytest.mark.parametrize(
    "text",
    [
        "На 0 ночей",
        "Перенеси на 12.07",
        "На 10 июля",
        "Бюджет 150 евро",
        "Уменьши бюджет на 10%",
        "Добавился ребёнок",
        "Только возвратные билеты",
    ],
)
def test_unsupported_changes_do_not_use_profile_defaults(text):
    assert parse_user_request(text, "G-0001").intent == "clarification"
    assert validate(text).intent == "clarification"


def test_first_request_does_not_accept_invented_trip_fields():
    u = validate("Бюджет 150000", nights=9, added_child_age=8, direct_only=True)
    assert u.constraints.model_dump(exclude_unset=True) == {"budget_rub": 150000}
    assert validate("В июле 2027", start_date="2027-07-01").intent == "clarification"
    assert parse_user_request("Хочу в Тулу за 150000 рублей", "G-0001").intent == "clarification"


def test_fallback_does_not_treat_whitespace_as_money():
    u = parse_user_request("Нужно уложиться в меньшую сумму", "G-0001")
    assert u.constraints.budget_rub is None
    assert u.budget_delta_rub is None


def test_explicit_release_preserves_other_overrides():
    from agent.domain.mipt_dialogue import follow_up

    ctx = {
        "last_outcome": "clarification",
        "current_constraints": {"direct_only": True, "free_cancellation_required": True},
    }
    release = follow_up("Бесплатная отмена не нужна.", "G-0002", ctx)
    assert release.constraints.model_dump(exclude_unset=True) == {
        "free_cancellation_required": False
    }
    assert follow_up("Бесплатная отмена не нужна?", "G-0002", ctx) is None
    assert follow_up("Повышаю бюджет до 270000, теперь можно с пересадкой", "G-0002", ctx) is None


def test_cannot_accept_unconfirmed_price_with_a_short_reply():
    from agent.domain.mipt_dialogue import follow_up

    ctx = {"last_outcome": "recommendation", "unconfirmed_price": True}
    assert follow_up("Да, подходит", "G-0002", ctx).intent == "clarification"
