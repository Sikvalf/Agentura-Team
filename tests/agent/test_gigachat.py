import json

import httpx
import pytest

from agent.integrations import gigachat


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


async def test_extractor_rejects_invalid_model_payload(monkeypatch):
    def respond(request):
        if request.url.path.endswith("/oauth"):
            return httpx.Response(200, json={"access_token": "test-token"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "Ошибка разбора"}}]})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        gigachat.httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs),
    )
    extractor = gigachat.GigaChatExtractor("test-key", "GIGACHAT_API_PERS", "test-model")
    with pytest.raises(gigachat.ExtractionUnavailable):
        await extractor.extract("Тест", "G-0001")
