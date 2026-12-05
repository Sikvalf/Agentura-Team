# REST/SSE контракт, v2

Базовый путь — `/api/v1`. UI и API доступны через nginx на порту 8080. Все изменяющие запросы требуют заголовок `Idempotency-Key` длиной 1–128 символов. Анонимные сессии принадлежат браузеру через `HttpOnly` cookie `travel_browser`.

## Маршруты

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/health` | Проверка API и доступности предметной SQLite |
| GET | `/api/v1/meta` | Группы, направления, сервисы и стартовые запросы |
| POST | `/api/v1/sessions` | Создать сессию; тело необязательно |
| GET | `/api/v1/sessions?cursor=…` | История текущего браузера, до 20 записей |
| GET | `/api/v1/sessions/{sid}` | Полный публичный snapshot |
| PATCH | `/api/v1/sessions/{sid}/group` | Выбрать группу и очистить устаревший результат |
| GET | `/api/v1/sessions/{sid}/messages?before=…` | История сообщений, до 50 записей |
| POST | `/api/v1/sessions/{sid}/messages` | Запустить обработку сообщения |
| POST | `/api/v1/sessions/{sid}/runs/{run_id}/cancel` | Отменить активный run |
| POST | `/api/v1/sessions/{sid}/runs/{run_id}/retry` | Повторить failed/interrupted/cancelled run |
| GET | `/api/v1/sessions/{sid}/events` | SSE с `run.updated`, `message.updated`, `state.updated` |

Старые `/trip-card`, `/searches`, `/selection`, `/checkout-offers`, `/orders` и `/payments` не входят в контракт.

## Создание сессии

```json
{"group_id":"G-0001"}
```

Можно передать пустое тело или `null`: справочный вопрос и запрос с недостающим контекстом обрабатываются без группы. Неизвестная группа при создании/смене возвращает 404 `GROUP_NOT_FOUND`.

Ответ `201` — snapshot. Идентификатор сессии находится в `session.id`.

## Сообщение

```json
{
  "text": "Подбери поездку в Стамбул на 5 ночей, бюджет до 180000 рублей.",
  "group_id": "G-0001"
}
```

`group_id` необязателен, если группа уже сохранена в сессии. Ответ `202`:

```json
{"message_id":"m_…","run_id":"r_…","status":"queued"}
```

Повтор с тем же ключом, путём и телом возвращает исходный ответ. Тот же ключ с другим телом возвращает 409 `IDEMPOTENCY_CONFLICT`.

## Snapshot

```json
{
  "session": {"id":"s_…","title":"…","created_at":"…","updated_at":"…"},
  "group_id": "G-0001",
  "messages": [],
  "messages_before": null,
  "active_run": null,
  "result": null,
  "results": [],
  "allowed_actions": {
    "send_message": true,
    "change_group": true,
    "requires_manual_review": false
  },
  "state_version": 0,
  "last_event_id": 0
}
```

`active_run.status`: `queued`, `running`, `completed`, `failed`, `interrupted` или `cancelled`. UI может опрашивать snapshot либо использовать SSE.

## TripResult

```json
{
  "outcome_type": "recommendation",
  "group_id": "G-0001",
  "destination": "IST",
  "recommended_flight_id": "FL-102",
  "recommended_hotel_id": "HT-045",
  "recommended_tour_id": null,
  "estimated_total_price_rub": 130500,
  "budget_condition": null,
  "decision_rationale": "…",
  "issues": [],
  "applied_rules": ["BUDGET_TOTAL"],
  "price_breakdown": {"flight":74200,"hotel":56300},
  "alternatives": [{"flights":[],"hotels":[]}],
  "requires_manual_review": false
}
```

Если после снижения бюджета прежний лимит покрывал вариант, ответ может содержать
`outcome_type: recommendation` с `budget_condition`. Для Q-003 это
`{"minimum_budget_rub":128005,"increase_rub":8005}`. Поле `budget_rub` содержит действующий
лимит 120000 ₽. Повышение требует явного сообщения пользователя с новым бюджетом.

При `clarification`/`rejection` рекомендованные ID и цена могут быть `null`. При `escalation` предварительные ID возможны, но `requires_manual_review=true`; это не подтверждение поездки. Неизвестная цена не равна нулю.

## InfoResult

```json
{
  "outcome_type": "info",
  "answer": "…",
  "sources": [
    {"document":"01_booking_rules.md","section":"…","text":"…","score":2}
  ]
}
```

## Ошибки

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Проверьте поля запроса",
    "retryable": false,
    "field_errors": []
  },
  "request_id": "req_…"
}
```

Основные коды: `NOT_FOUND`, `GROUP_NOT_FOUND`, `VALIDATION_ERROR`, `IDEMPOTENCY_CONFLICT`, `RUN_LIMIT`, `RUN_NOT_RETRYABLE`, `ORIGIN_REJECTED`, `MIPT_DATA_UNAVAILABLE`.
