"""Extract travel constraints from natural language using GigaChat."""

import asyncio
import json
import logging
import re
import ssl
import time
import uuid
from pathlib import Path

import httpx

from agent.domain.mipt_models import RequestExtraction, Understanding
from agent.domain.mipt_understanding import DESTINATIONS, parse_user_request
from agent.persistence.run_costs import RunUsage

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
Обычный подбор поездки, например «подбери отель с завтраком», — planning.
Состав из профиля задаёт сервер. Не предполагай ограничения, которых пользователь не называл.
«Можно пакетный тур» — package_allowed. Просьба именно оформить тур — ещё и
package_requested. Запрос совершить или подтвердить действие — confirmation.
Вопрос об общих правилах — info. Изменение действующей поездки — replanning.
Если запрос вне задачи, верни clarification и краткое уточнение.
Примеры:
«Хочу в Тулу за 150 000 рублей» → {{"intent": "planning", "constraints": {{"destination": "Тула", "budget_rub": 150000}}}}
«Бюджет сократился на 20000» → {{"intent": "replanning", "constraints": {{}}, "budget_delta_rub": -20000}}
"""

CHANGE_MARKERS = re.compile(r"сократ|уменьш|увелич|прибав|добав|подним|скин|накин|плюс|минус")


class ExtractionUnavailable(Exception):
    """The provider did not return a usable extraction."""


def _amounts_in_text(text: str) -> set[int]:
    """Every amount a user could mean, so model-invented budgets can be rejected."""
    amounts = set()
    for match in re.finditer(r"(\d[\d\s]*\d|\d)\s*(тыс\w*)?", text.casefold()):
        raw = int(re.sub(r"\D", "", match[1]))
        amounts.add(raw)
        if match[2]:
            amounts.add(raw * 1000)
    return amounts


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
        self, text: str, group_id: str | None, *, usage: RunUsage | None = None
    ) -> Understanding:
        if time.monotonic() < self._retry_after:
            # Recent failure: skip the slow timeout and let the caller degrade at once.
            raise ExtractionUnavailable("GigaChat cooldown after a recent failure")
        async with (
            self._chat_slots,
            httpx.AsyncClient(verify=self._tls, timeout=15, trust_env=False) as client,
        ):
            for attempt in range(2):
                try:
                    extracted = await self._request_extraction(client, text, usage)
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
        # The model may only restate amounts the user actually wrote.
        amounts = _amounts_in_text(text)
        if (
            "budget_rub" in patch
            and "budget_rub" not in baseline.constraints.model_fields_set
            and patch["budget_rub"] not in amounts
        ):
            del patch["budget_rub"]
        delta = result.get("budget_delta_rub")
        if delta is not None and baseline.budget_delta_rub is None:
            if abs(delta) not in amounts:
                del result["budget_delta_rub"]
            elif not CHANGE_MARKERS.search(text.casefold()):
                # The model read an absolute limit as a change; restore the absolute value.
                del result["budget_delta_rub"]
                patch.setdefault("budget_rub", abs(delta))
        destination = patch.get("destination")
        if destination and destination not in DESTINATIONS:
            code = next(
                (
                    known
                    for known, name in DESTINATIONS.items()
                    if re.fullmatch(name, destination.casefold().replace("ё", "е"))
                ),
                None,
            )
            if code:
                patch["destination"] = code
            else:
                patch.pop("destination")
                result["intent"] = "clarification"
                questions = list(result.get("questions") or [])
                place = "" if destination.isupper() else f"«{destination}» "
                questions.append(
                    f"Направление {place}пока недоступно. Могу подобрать поездку "
                    "в Стамбул, Дубай, Бангкок, Анталью, Барселону или на Пхукет."
                )
                result["questions"] = questions
        if baseline.intent in {"confirmation", "info"}:
            result["intent"] = baseline.intent
        elif baseline.constraints.model_fields_set and extracted.intent == "info":
            result["intent"] = baseline.intent
        if result["intent"] == "confirmation":
            patch["confirmation_requested"] = True
        if not group_id and result["intent"] != "info":
            result["intent"] = "clarification"
        return Understanding.model_validate({**result, "group_id": group_id})
