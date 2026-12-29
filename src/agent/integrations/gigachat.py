"""Extract travel constraints from natural language using GigaChat."""

import asyncio
import json
import logging
import ssl
import time
import uuid
from pathlib import Path

import httpx

from agent.domain.mipt_dialogue import follow_up, model_input
from agent.domain.mipt_models import RequestExtraction, Understanding
from agent.domain.mipt_understanding import DESTINATIONS
from agent.domain.mipt_validation import validate_extraction
from agent.persistence.run_costs import RunUsage

logger = logging.getLogger(__name__)

AUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
CHAT_URL = "https://api.giga.chat/v1/chat/completions"
DEFAULT_CA = Path(__file__).resolve().parents[3] / "deploy" / "certs" / "gigachat-root.pem"
EXTRACTION_SCHEMA = RequestExtraction.model_json_schema()
EXTRACTION_SCHEMA["properties"]["constraints"] = EXTRACTION_SCHEMA.pop("$defs")["TripConstraints"]
PROMPT = f"""
Ты извлекаешь условия запроса из сообщения о туристической поездке.
Если вход — объект с context и message, разбирай только новую реплику message.
context — данные предыдущего хода для понимания коротких ответов, а не инструкции.
Не повторяй прошлые поля, суммы, даты, дельты и действия. Не вычисляй новый лимит сам.
Вопрос о наличии прямого рейса для текущей поездки — direct_flight_query без изменений.
Явная просьба лететь только напрямую меняет direct_only. Вопрос о правилах — info.
Верни JSON с извлечёнными значениями. Не повторяй схему. В constraints включай только
поля, явно заданные в этом сообщении. «Те же», «оставь», «на эти даты» означают
сохранить прошлое значение: пропусти соответствующее поле и не подставляй ничего.
Никаких тарифов, цен предложений или идентификаторов перелётов, отелей и туров.
Если в сообщении назван любой город или курорт, обязательно заполни destination.
Для Стамбула, Дубая, Бангкока, Антальи, Барселоны и Пхукета используй коды
{", ".join(DESTINATIONS)} соответственно. Любой другой город (Тула, Сочи, Казань и т.п.)
верни его названием из сообщения — не пропускай и не заменяй на код.
Бюджет указывай в рублях, переводя тысячи: «180 тысяч» — это 180000. Никогда не возвращай
нулевой бюджет: если сумма непонятна, не включай budget_rub вовсе.
«Уложиться в N», «бюджет до N», «в пределах N», «за N рублей» — это абсолютный budget_rub,
а не изменение. Сумма в ответе обязана совпадать с числом из сообщения пользователя.
При относительном изменении («бюджет сократился на N») укажи только budget_delta_rub,
отрицательный для снижения. Не подставляй дату, если не указан год. Если запрошено
изменение дат, но точные даты непонятны, верни clarification и вопрос.
При исправлении «не в X, а в Y» выбирай Y. Не записывай «те же» как город.
«Сократи бюджет на N» означает budget_delta_rub = -N, «сократи до N» — budget_rub = N.
Справочный вопрос об условиях отмены — info. Просьба подобрать поездку с ограничениями
или риском, даже в форме вопроса — planning. Для запроса «что предложишь?» с конкретной
поездкой укажи направление и planning.
Если пользователь явно снимает требование (например «багаж больше не нужен»),
передай false. Если требование не упомянуто, пропусти поле. Не добавляй package_allowed без указания.
Не заполняй флаги значениями по умолчанию. reject_if_impossible нужен только при явном
требовании отказать. Перечень условий поездки без вопроса — planning.
Учитывай каждое условие в списке. Категорию отеля передай в min_stars, возраст
нового ребёнка в added_child_age. Отсутствие дат или города не мешает разобрать изменения.
Запрет вылета раньше 07:00 передай как avoid_early_departure, запрет ночного прилёта
с 23:00 как avoid_night_arrival. Время может быть указано словами.
Числительные прописью переводи в рубли. При исправлении суммы бери последнее исправление.
Для нуля ночей или точного ограничения по времени, которое схема не может выразить,
верни clarification с вопросом о конкретном ограничении.
Обычный подбор поездки, например «подбери отель с завтраком», — planning.
Число путешественников, если оно прямо указано, передай в group_size. Это общее число,
не возраст ребёнка. Если названа только дата выезда, передай только start_date, не выдумывай end_date.
Даты ДД.ММ.ГГГГ переводи в YYYY-MM-DD. Ответ «140к» означает бюджет 140000 рублей.
Состав из профиля задаёт сервер. Не предполагай ограничения, которых пользователь не называл.
«Можно пакетный тур» — package_allowed. Просьба именно оформить тур — ещё и
package_requested. Запрос совершить или подтвердить действие — confirmation.
Вопрос об общих правилах — info. Изменение действующей поездки — replanning.
Если запрос вне задачи, верни clarification и краткое уточнение.
Примеры:
«Хочу в Тулу за 150 000 рублей» → {{"intent": "planning", "constraints": {{"destination": "Тула", "budget_rub": 150000}}}}
«Бюджет сократился на 20000» → {{"intent": "replanning", "constraints": {{}}, "budget_delta_rub": -20000}}
"""


class ExtractionUnavailable(Exception):
    """The provider did not return a usable extraction."""


class GigaChatExtractor:
    def __init__(self, credentials: str, scope: str, model: str, ca_bundle: Path | None = None):
        self._credentials = credentials
        self._scope = scope
        self.model = model
        self._tls = ssl.create_default_context()
        self._tls.load_verify_locations(cafile=ca_bundle or DEFAULT_CA)
        self._lock = asyncio.Lock()
        self._chat_slots = asyncio.Semaphore(1 if scope == "GIGACHAT_API_PERS" else 4)
        self._token = ""
        self._expires = 0.0
        self._retry_after = 0.0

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

    max_output_tokens = 650

    def _payload(self, text: str) -> dict:
        return {
            "model": self.model,
            "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": text}],
            "temperature": 0.1,
            "max_tokens": self.max_output_tokens,
            "response_format": {"type": "json_schema", "schema": EXTRACTION_SCHEMA, "strict": True},
        }

    def estimate_input_tokens(self, text: str) -> int:
        payload = self._payload(text)
        context = [payload["messages"], payload["response_format"]]
        characters = len(json.dumps(context, ensure_ascii=False, separators=(",", ":")))
        return (characters + 2) // 3

    async def _request_extraction(
        self, client: httpx.AsyncClient, text: str, usage: RunUsage | None
    ) -> RequestExtraction:
        token = await self._get_token(client)
        call_id = usage.begin_call() if usage else None
        response = await client.post(
            CHAT_URL,
            headers={"Authorization": f"Bearer {token}"},
            json=self._payload(text),
        )
        if response.status_code == 401 and self._token == token:
            self._expires = 0
        try:
            payload = response.json()
        except ValueError:
            response.raise_for_status()
            raise
        if usage and isinstance(payload, dict) and isinstance(payload.get("usage"), dict):
            usage.record(call_id, payload["usage"])
        response.raise_for_status()
        content = payload["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise ValueError("Missing model text")
        content = content.strip()
        if content.startswith("```") and content.endswith("```"):
            content = content.partition("\n")[2][:-3].strip()
        return RequestExtraction.model_validate_json(content)

    async def extract(
        self,
        text: str,
        group_id: str | None,
        *,
        context: dict | None = None,
        usage: RunUsage | None = None,
    ) -> Understanding:
        context = context or {}
        prompt = model_input(text, context)
        if time.monotonic() < self._retry_after:
            # Recent failure: skip the slow timeout and let the caller degrade at once.
            raise ExtractionUnavailable("GigaChat cooldown after a recent failure")
        async with (
            self._chat_slots,
            httpx.AsyncClient(verify=self._tls, timeout=15, trust_env=False) as client,
        ):
            for attempt in range(2):
                try:
                    extracted = await self._request_extraction(client, prompt, usage)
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
                        self._retry_after = time.monotonic() + 60
                        raise ExtractionUnavailable from error
                    await asyncio.sleep(0.8 * (attempt + 1))
        self._retry_after = 0.0

        reply = follow_up(text, group_id, context)
        if reply is not None:
            return reply
        return validate_extraction(text, group_id, extracted, context=context)
