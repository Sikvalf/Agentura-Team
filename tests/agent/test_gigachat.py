import json

import httpx
import pytest

from agent.integrations import gigachat

REAL_ASYNC_CLIENT = httpx.AsyncClient


async def test_extractor_does_not_weaken_explicit_requirements(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path.endswith("/oauth"):
            return httpx.Response(200, json={"access_token": "test-token"})
        assert request.headers["Authorization"] == "Bearer test-token"
        payload = json.loads(request.content)
        assert payload["messages"][-1]["content"] == "Только прямой рейс, бюджет до 160000."
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "intent": "planning",
                                    "constraints": {"direct_only": False, "budget_rub": 200000},
                                }
                            ),
                        },
                    },
                ],
            },
        )

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        gigachat.httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs),
    )
    extractor = gigachat.GigaChatExtractor("test-key", "GIGACHAT_API_PERS", "test-model")
    for _ in range(2):
        result = await extractor.extract("Только прямой рейс, бюджет до 160000.", "G-0002")
        assert result.constraints.model_dump(exclude_unset=True) == {
            "direct_only": True,
            "budget_rub": 160000,
        }
    assert len(requests) == 3


async def test_extractor_drops_zero_budget_invented_by_the_model(monkeypatch):
    def respond(request):
        if request.url.path.endswith("/oauth"):
            return httpx.Response(200, json={"access_token": "test-token"})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"intent": "planning", "constraints": {"budget_rub": 0}}
                            ),
                        },
                    },
                ],
            },
        )

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        gigachat.httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs),
    )
    extractor = gigachat.GigaChatExtractor("test-key", "GIGACHAT_API_PERS", "test-model")
    result = await extractor.extract("Денег немного, примерно сто восемьдесят тысяч.", "G-0001")
    assert "budget_rub" not in result.constraints.model_dump(exclude_unset=True)


def _mock_model(monkeypatch, payload):
    def respond(request):
        if request.url.path.endswith("/oauth"):
            return httpx.Response(200, json={"access_token": "test-token"})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(payload)}}]},
        )

    monkeypatch.setattr(
        gigachat.httpx,
        "AsyncClient",
        lambda **kwargs: REAL_ASYNC_CLIENT(transport=httpx.MockTransport(respond), **kwargs),
    )
    return gigachat.GigaChatExtractor("test-key", "GIGACHAT_API_PERS", "test-model")


async def test_extractor_rejects_budgets_absent_from_the_message(monkeypatch):
    extractor = _mock_model(
        monkeypatch, {"intent": "planning", "constraints": {"budget_rub": 200010}}
    )
    result = await extractor.extract("Хочу в Стамбул, примерно 200 тысяч есть.", "G-0001")
    assert "budget_rub" not in result.constraints.model_dump(exclude_unset=True)

    extractor = _mock_model(
        monkeypatch, {"intent": "planning", "constraints": {}, "budget_delta_rub": -200010}
    )
    result = await extractor.extract("Хочу в Стамбул, примерно 200 тысяч есть.", "G-0001")
    assert result.budget_delta_rub is None


async def test_extractor_restores_absolute_budget_from_a_bogus_delta(monkeypatch):
    extractor = _mock_model(
        monkeypatch, {"intent": "planning", "constraints": {}, "budget_delta_rub": -150000}
    )
    result = await extractor.extract("Хочу в Тулу за 150 000 рублей.", "G-0001")
    assert result.budget_delta_rub is None
    assert result.constraints.budget_rub == 150000


async def test_extractor_keeps_deltas_with_explicit_change_markers(monkeypatch):
    extractor = _mock_model(
        monkeypatch, {"intent": "replanning", "constraints": {}, "budget_delta_rub": -20000}
    )
    result = await extractor.extract("Скинь бюджет на 20000.", "G-0001")
    assert result.budget_delta_rub == -20000


async def test_extractor_turns_unknown_destinations_into_clarification(monkeypatch):
    extractor = _mock_model(
        monkeypatch, {"intent": "planning", "constraints": {"destination": "Тула"}}
    )
    result = await extractor.extract("Хочу в Тулу за 150 000 рублей.", "G-0001")
    assert result.intent == "clarification"
    assert "Тула" in result.questions[-1]
    assert "destination" not in result.constraints.model_dump(exclude_unset=True)
    assert result.constraints.budget_rub == 150000


async def test_extractor_normalizes_known_destination_names(monkeypatch):
    extractor = _mock_model(
        monkeypatch, {"intent": "planning", "constraints": {"destination": "Стамбул"}}
    )
    result = await extractor.extract("Хочу в Стамбул.", "G-0001")
    assert result.constraints.destination == "IST"


async def test_extractor_rejects_invalid_model_payload(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path.endswith("/oauth"):
            return httpx.Response(200, json={"access_token": "test-token"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "Ошибка разбора"}}]})

    monkeypatch.setattr(
        gigachat.httpx,
        "AsyncClient",
        lambda **kwargs: REAL_ASYNC_CLIENT(transport=httpx.MockTransport(respond), **kwargs),
    )
    extractor = gigachat.GigaChatExtractor("test-key", "GIGACHAT_API_PERS", "test-model")
    with pytest.raises(gigachat.ExtractionUnavailable):
        await extractor.extract("Тест", "G-0001")
    sent = len(requests)
    # A fresh failure opens the circuit breaker: the next call fails fast, without HTTP.
    with pytest.raises(gigachat.ExtractionUnavailable):
        await extractor.extract("Тест", "G-0001")
    assert len(requests) == sent
