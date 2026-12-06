"""Extract travel constraints from natural language using GigaChat."""

import asyncio
import logging
import ssl
import time
import uuid
from pathlib import Path

import httpx

from agent.domain.mipt_models import RequestExtraction, Understanding
from agent.domain.mipt_understanding import DESTINATIONS, parse_user_request

logger = logging.getLogger(__name__)

AUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
CHAT_URL = "https://api.giga.chat/v1/chat/completions"
DEFAULT_CA = Path(__file__).resolve().parents[3] / "deploy" / "certs" / "gigachat-root.pem"
EXTRACTION_SCHEMA = RequestExtraction.model_json_schema()
EXTRACTION_SCHEMA["properties"]["constraints"] = EXTRACTION_SCHEMA.pop("$defs")["TripConstraints"]
PROMPT = f"""
Ты извлекаешь условия запроса из сообщения о туристической поездке.
Верни JSON с извлечёнными значениями. Не повторяй схему. В constraints включай только
поля, явно заданные в этом сообщении. «Те же», «оставь», «на эти даты» означают
сохранить прошлое значение: пропусти соответствующее поле и не подставляй ничего.
Никаких тарифов, цен предложений или идентификаторов перелётов, отелей и туров.
Для направления используй коды {", ".join(DESTINATIONS)} для Стамбула, Дубая, Бангкока,
Антальи, Барселоны и Пхукета соответственно. Для других городов верни их название.
Бюджет указывай в рублях, переводя тысячи: «180 тысяч» — это 180000. Никогда не возвращай
нулевой бюджет: если сумма непонятна, не включай budget_rub вовсе.
«Уложиться в N», «бюджет до N», «в пределах N» — это абсолютный budget_rub, а не изменение.
При относительном изменении («бюджет сократился на N») укажи только budget_delta_rub,
отрицательный для снижения. Не подставляй дату, если не указан год. Если запрошено
изменение дат, но точные даты непонятны, верни clarification и вопрос.
Обычный подбор поездки, например «подбери отель с завтраком», — planning.
Состав из профиля задаёт сервер. Не предполагай ограничения, которых пользователь не называл.
«Можно пакетный тур» — package_allowed. Просьба именно оформить тур — ещё и
package_requested. Запрос совершить или подтвердить действие — confirmation.
Вопрос об общих правилах — info. Изменение действующей поездки — replanning.
Если запрос вне задачи, верни clarification и краткое уточнение.
"""


class ExtractionUnavailable(Exception):
    """The provider did not return a usable extraction."""


class GigaChatExtractor:
    def __init__(self, credentials: str, scope: str, model: str, ca_bundle: Path | None = None):
        self._credentials = credentials
        self._scope = scope
        self._model = model
        self._tls = ssl.create_default_context()
        self._tls.load_verify_locations(cafile=ca_bundle or DEFAULT_CA)
        self._lock = asyncio.Lock()
        self._chat_slots = asyncio.Semaphore(1 if scope == "GIGACHAT_API_PERS" else 4)
        self._token = ""
        self._expires = 0.0

    async def _get_token(self, client: httpx.AsyncClient) -> str:
        async with self._lock:
            if time.monotonic() >= self._expires:
                response = await client.post(
                    AUTH_URL,
                    headers={
                        "Authorization": f"Basic {self._credentials}",
                        "RqUID": str(uuid.uuid4()),
                    },
                    data={"scope": self._scope},
                )
                response.raise_for_status()
                token = response.json()["access_token"]
                if not isinstance(token, str) or not token:
                    raise ValueError("Empty access token")
                self._token = token
                self._expires = time.monotonic() + 25 * 60
            return self._token

    async def _request_extraction(self, client: httpx.AsyncClient, text: str) -> RequestExtraction:
        token = await self._get_token(client)
        response = await client.post(
            CHAT_URL,
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": self._model,
                "messages": [
                    {"role": "system", "content": PROMPT},
                    {"role": "user", "content": text},
                ],
                "temperature": 0.1,
                "max_tokens": 650,
                "response_format": {
                    "type": "json_schema",
                    "schema": EXTRACTION_SCHEMA,
                    "strict": True,
                },
            },
        )
        if response.status_code == 401 and self._token == token:
            self._expires = 0
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"].strip()
        if content.startswith("```") and content.endswith("```"):
            content = content.partition("\n")[2][:-3].strip()
        return RequestExtraction.model_validate_json(content)

    async def extract(self, text: str, group_id: str | None) -> Understanding:
        async with (
            self._chat_slots,
            httpx.AsyncClient(verify=self._tls, timeout=12, trust_env=False) as client,
        ):
            for attempt in range(2):
                try:
                    extracted = await self._request_extraction(client, text)
                    break
                except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError) as error:
                    status = (
                        error.response.status_code
                        if isinstance(error, httpx.HTTPStatusError)
                        else None
                    )
                    if attempt or (
                        status is not None and status not in {401, 429, 500, 502, 503, 504}
                    ):
                        logger.warning(
                            "GigaChat extraction failed (%s)", status or type(error).__name__
                        )
                        raise ExtractionUnavailable from error
                    await asyncio.sleep(0.4)

        baseline = parse_user_request(text, group_id)
        patch = {
            key: value
            for key, value in extracted.constraints.model_dump(exclude_unset=True).items()
            if key != "reject_if_impossible" and value is not None and value is not False
        }
        if patch.get("budget_rub") == 0:
            # Models sometimes turn «180 тысяч» into 0; zero is never a usable budget.
            del patch["budget_rub"]
        # Preserve explicit requirements recognized by the deterministic parser.
        patch.update(baseline.constraints.model_dump(exclude_unset=True))
        if patch.get("package_allowed") is False:
            patch.pop("package_requested", None)
        result = extracted.model_dump(exclude_unset=True)
        result["constraints"] = patch
        if baseline.budget_delta_rub is not None:
            result["budget_delta_rub"] = baseline.budget_delta_rub
            patch.pop("budget_rub", None)
        elif baseline.constraints.budget_rub is not None:
            result.pop("budget_delta_rub", None)
        if baseline.intent in {"confirmation", "info"}:
            result["intent"] = baseline.intent
        elif baseline.constraints.model_fields_set and extracted.intent == "info":
            result["intent"] = baseline.intent
        if result["intent"] == "confirmation":
            patch["confirmation_requested"] = True
        if not group_id and result["intent"] != "info":
            result["intent"] = "clarification"
        return Understanding.model_validate({**result, "group_id": group_id})
