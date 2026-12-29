# Агентура · MIPT Travel Agent

Учебный travel-агент команды «Агентура»: подбирает перелёт, отель и пакетный тур по профилям групп МФТИ, отвечает на вопросы по правилам, пересобирает решение после изменений и эскалирует рискованные сценарии.

Проект адаптирован из хакатонного backend. Сохранены FastAPI, LangGraph checkpoints, SQLite-сессии, idempotency, SSE, React/nginx и Docker. Крым, поезда, mock-provider, бронирование и оплата удалены из предметного контура.

## Быстрый запуск

Нужны Docker и Docker Compose ≥2.24. Без ключа приложение использует локальный разбор запросов.

```sh
git clone https://github.com/Sikvalf/Agentura-Team.git
cd Agentura-Team
git checkout feature/request-metrics
docker compose up --build
```

- Интерфейс: http://localhost:8080
- OpenAPI: http://localhost:8080/docs
- Healthcheck: http://localhost:8080/health
- Профиль путешественника: http://localhost:8080/profile
- Диагностика: http://localhost:8080/admin

### Аккаунты и диагностика

Зарегистрируйтесь на главной странице по имени, email и паролю от 15 символов.
Укажите в профиле группу по умолчанию из учебного каталога. История поездок доступна
после входа с другого устройства. Гостевая история остаётся в исходном браузере.
Email используется как логин. Подтверждение адреса и восстановление пароля по почте
в текущую версию не входят.

Чтобы создать отдельный аккаунт администратора, выполните команду в терминале
запущенного Compose-проекта. Пароль вводится интерактивно.

```sh
docker compose exec agent python -m agent.admin ops@example.org
```

Для локального backend используйте `uv run python -m agent.admin ops@example.org`.
Войдите с этим аккаунтом на `/admin`. Панель показывает число аккаунтов и поездок,
режимы планирования и разбора запросов, ID, статусы и исходы последних поездок.

В разделе «Стоимость запросов» видны последние 30 запусков с момента включения учёта.
При приёме сообщения сервер сохраняет прогноз для одной генерации. Вход оценивается
по длине системного промпта, сообщения и JSON-схемы (примерно три символа на токен).
Для выхода берётся медиана по последним 31 ответам той же модели с известным расходом, при первом
запуске — половина лимита 650 токенов. После завершения сервер суммирует
`usage.total_tokens` всех попыток, включая ответы с непригодным JSON.
Для потерянного ответа или ответа без статистики панель показывает неизвестный расход
либо нижнюю границу по известным вызовам. Локальный разбор расходует 0 токенов.
Повторный POST с тем же ключом идемпотентности сохраняет первоначальный прогноз.

Рубли для Max — справочный эквивалент по ставке 1 950 ₽ за 3 млн токенов из
[архивного пакета](https://cdn-app.sberdevices.ru/misc/0.0.0/assets/bsm-docs/individual-tariffs-pre-01-11-26.pdf). Ставка сохраняется при создании запуска. В пределах
[бесплатной квоты](https://developers.sber.ru/docs/ru/gigachat/tariffs/individual-tariffs)
денежная оплата составляет 0 ₽. Для моделей без справочной ставки админка показывает
«Ставка не задана» даже при нулевом расходе токенов.

Диагностика показывает последние 30 запусков. История в БД растёт без автоматической
очистки. При настройке срока хранения сохраняйте активные запуски и последние 31
вызов с известным числом выходных токенов для каждой модели. Они нужны для прогноза.
Удаляйте связанные записи `llm_calls` перед `run_costs` в одной транзакции.

Аккаунты, хеши паролей, сессии входа и история хранятся в `AGENT_DB_PATH`, в Compose
это том `agent_data`. Для публичного развёртывания используйте HTTPS,
установите `COOKIE_SECURE=true` и задайте точный внешний `APP_ORIGIN`.
Установите `ALLOW_GUEST_TRIPS=false`, чтобы для планирования требовался вход.

Compose запускает два сервиса: `app` (React/nginx) и `agent` (FastAPI). При сборке CSV автоматически импортируются в SQLite. Состояние сессий и checkpoints хранятся в volume `agent_data`; `docker compose down` его не удаляет.

```sh
docker compose logs agent
docker compose down
```

## Что реализовано

- Воспроизводимый импорт CSV → SQLite с PK, FK, CHECK и индексами.
- Read-only репозиторий: только параметризованные запросы; LLM не получает SQL или filesystem/shell tools.
- Детерминированный parser → typed constraints → planner → typed result.
- Жёсткие ограничения фильтруют варианты; мягкие предпочтения влияют на ранжирование.
- Стоимость считает Python-код, а не LLM. Неизвестная детская доплата не заменяется нулём.
- Пакетный тур сравнивается с раздельной сборкой по правилу 10% и проверяется по бюджету.
- Пять исходов: `recommendation`, `info`, `clarification`, `rejection`, `escalation`.
- Гибридный поиск по нумерованным Markdown-правилам с указанием документа и раздела.
- LangGraph `understand → decide → execute`, SQLite checkpoints и сохранение истории.
- React UI: выбор группы, сообщения, результат, цена, ID, ограничения и источники.

### Семантический поиск по правилам

Docker загружает квантованный [multilingual-e5-small](https://huggingface.co/Xenova/multilingual-e5-small)
при сборке. Для локального запуска после `uv sync --locked` выполните
`uv run python scripts/download_e5.py` и перезапустите агент. Скрипт проверяет SHA-256
и сохраняет около 145 МиБ в `.cache/e5`. Во время работы запросы к модели идут локально на CPU.

Для каждого правила поиск учитывает косинусное сходство E5 и совпадения префиксов.
Порог 0,825 подобран на примерах этого корпуса. При двух и более совпадениях поиск
также сохраняет буквальные совпадения ниже порога. Без весов остаётся лексический поиск.
Режим `MIPT_UNDERSTANDING_MODE` управляет разбором запросов отдельно от поиска.

### GigaChat

Задайте `GIGACHAT_CREDENTIALS` и `GIGACHAT_SCOPE` в корневом `.env`. При наличии ключа
FastAPI использует GigaChat для извлечения условий из текущего сообщения. Отбор предложений и
расчёт стоимости выполняет Python. В режиме GigaChat модель извлекает изменения один раз.
Семантический валидатор сверяет суммы, направления, даты и обязательные ограничения с сообщением.
Он сохраняет явно снятые требования, проверяет условия профиля через планировщик и запрашивает
уточнение при неоднозначности. Справочные вопросы не меняют параметры поездки.
Полный локальный парсер запускается отдельно в baseline или при недоступности GigaChat. Действующие условия поездки хранятся в сессии.

Для запуска без сетевых запросов к модели задайте `MIPT_UNDERSTANDING_MODE=baseline`.
Для демонстрации расчёта стоимости выбрана `GigaChat-2-Max`. Кейс МФТИ допускает
выбор модели через `GIGACHAT_MODEL`. Для локального разбора задайте `MIPT_UNDERSTANDING_MODE=baseline`.
Docker-образ содержит публичный сертификат Минцифры из
[официальной инструкции GigaChat](https://developers.sber.ru/docs/ru/gigachat/certificates).
Путь к другому CA-файлу можно задать через `GIGACHAT_CA_BUNDLE_FILE`.

### Даты и состав группы

Учебный каталог не содержит календаря доступности и тарифов для произвольного состава.
Для каждой группы проверяется период из `travel_groups.csv` и состав из `group_members.csv`.
Например, для G-0001 это 10–15 июля 2026 года и три участника. Это синтетические данные.

- Можно ввести диапазон `10.07.2026 — 15.07.2026` или даты в формате `2026-07-10`.
  При переносе только выезда сохраняется длительность поездки. Если она ещё не задана,
  используется длительность из профиля.
- В запросе `Стамбул, 10.05.2026, 5 человек` агент проверит оба условия. При отсутствии
  тарифа он покажет параметры группы и не рассчитает неподтверждённую стоимость.
  Добавление ребёнка с известным возрастом обрабатывается отдельно согласно Q-008.
- Чтобы явно вернуться к исходным датам и составу, напишите **«Даты и состав группы»**.
  Бюджет и другие ограничения сохраняются. Лимит можно задать коротким ответом `140к` или `140000`.
  Изменение бюджета само по себе не подтверждает замену дат или состава.

## Данные МФТИ

В `data/mipt` находятся исходные материалы кейса:

- 20 QA-кейсов;
- 6 групп и 10 путешественников;
- 12 перелётов, 12 отелей и 3 тура;
- 4 документа правил;
- reference-файлы рекомендаций.

Рабочая `travelers.sqlite` не коммитится. Создать её локально:

```sh
python3 scripts/import_mipt_data.py
```

Повторный импорт атомарно заменяет БД и не дублирует записи. Для произвольных путей:

```sh
python3 scripts/import_mipt_data.py --data-dir data/mipt/travelers --output /tmp/mipt.sqlite
```

## Пример API

Одна сессия соответствует одному диалогу. `HttpOnly` cookie связывает сессии с браузером. Для каждого изменяющего запроса нужен уникальный `Idempotency-Key`; повтор того же действия выполняется с прежним ключом.

```sh
# 1. Создать сессию для группы G-0001
curl -c /tmp/agentura.cookies -b /tmp/agentura.cookies \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: create-001' \
  -d '{"group_id":"G-0001"}' http://localhost:8080/api/v1/sessions

# 2. Подставить полученный session.id
curl -c /tmp/agentura.cookies -b /tmp/agentura.cookies \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: message-001' \
  -d '{"text":"Подбери поездку в Стамбул на 5 ночей для семьи с ребёнком, бюджет до 180000 рублей, без ночного прилёта."}' \
  http://localhost:8080/api/v1/sessions/SESSION_ID/messages

# 3. Читать до завершения active_run
curl -c /tmp/agentura.cookies -b /tmp/agentura.cookies \
  http://localhost:8080/api/v1/sessions/SESSION_ID
```

Для Q-001 результат содержит `FL-102`, `HT-045`, стоимость `130500 ₽` и разложение `74200 + 56300`.

Группу можно сменить через `PATCH /api/v1/sessions/{id}/group` с `{"group_id":"G-0002"}`. Поток событий доступен через `GET /api/v1/sessions/{id}/events`. Подробный контракт: [docs/api-contract.md](docs/api-contract.md).

## QA-оценка

```sh
python3 scripts/import_mipt_data.py
PYTHONPATH=src uv run python scripts/run_mipt_qa.py --strict-reference --output /tmp/mipt-qa-report.json
```

Чтобы проверить API вместе с LangGraph и состоянием сессий, запустите приложение и выполните:

```sh
uv run python scripts/run_mipt_qa.py --strict-reference --base-url http://127.0.0.1:8080 --output /tmp/mipt-http-report.json
```

Для проверки только локального разбора в HTTP-прогоне добавьте `--skip-llm-dialogues`.
Дополнительные диалоги команды хранятся в `tests/agent/fixtures/mipt_dialogues.jsonl`.
Runner возвращает ненулевой exit code при любом неразрешённом расхождении.
Флаг `--strict-reference` возвращает ненулевой код даже при документированном
расхождении с выданным эталоном. Результат исходного набора:

- тип ответа совпадает в **20 из 20** кейсов.
- ожидаемые наборы ID совпадают в **9 из 9** кейсов.

### Известные проблемы исходных данных

- **Q-003:** после уменьшения бюджета остаётся 120000 ₽. Expected `FL-412 + HT-301` стоит 128005 ₽, `TR-114` — 128000 ₽. Агент показывает **условную рекомендацию** `FL-412 + HT-301` с `budget_condition`. Текущий бюджет остаётся 120000 ₽, пока пользователь явно не повысит его на 8005 ₽.
- **Q-008:** детских тарифов и правил доплаты нет. Показывается только известная стоимость и `CHILD_PRICE_NOT_AVAILABLE`.
- В reference стоимости отелей есть расхождения с `price_per_night × nights`: DXB 84180 вместо 84200, BKK 67680 вместо 67700, AYT 58205 вместо 58200. Planner использует исходные CSV.
- В выданном архиве отсутствуют упомянутые в описании `05_agent_behavior.md`, `trip_plans_gold.jsonl`, `change_requests_gold.jsonl` и `categories.md`.

## Локальная разработка

Нужны Python 3.12 и [uv](https://docs.astral.sh/uv/):

Для запуска на хосте из корня проекта переопределите контейнерные пути из `.env`
в текущем терминале. Для Bash используйте следующие команды.

```sh
export MIPT_DATABASE_PATH=data/mipt/travelers.sqlite
export MIPT_DOCUMENTS_DIR=data/mipt/documents
export AGENT_DB_PATH=data/agent.sqlite3
export AGENT_CHECKPOINT_PATH=data/checkpoints.sqlite3
uv sync --locked
python3 scripts/import_mipt_data.py
uv run uvicorn agent.main:app --host 127.0.0.1 --port 8080
```

Frontend отдельно:

```sh
cd src/frontend
npm ci
npm run dev
```

Для автоматических проверок используйте те же переменные в отдельном терминале.
Для проверки через интерфейс откройте [ручные сценарии](docs/manual-tests.md).

```sh
uv run ruff check src/agent tests/agent scripts
uv run ruff format --check src/agent tests/agent scripts
uv run python -m pytest tests/agent
cd src/frontend && npm test && npm run build
cd ../.. && docker compose --env-file .env.example config --quiet
```

## Конфигурация

| Переменная | Назначение / значение в Compose |
|---|---|
| `AGENT_DB_PATH` | `/data/agent.sqlite3` — сессии, сообщения, idempotency |
| `AGENT_CHECKPOINT_PATH` | `/data/checkpoints.sqlite3` — LangGraph checkpoints |
| `MIPT_DATABASE_PATH` | `/app/data/mipt/travelers.sqlite` — read-only данные кейса |
| `MIPT_DOCUMENTS_DIR` | `/app/data/mipt/documents` — правила для RAG |
| `COOKIE_SECURE` | `false` для localhost HTTP, `true` при HTTPS |
| `APP_ORIGIN` | Внешний origin для проверки изменяющих запросов за прокси |
| `ALLOW_GUEST_TRIPS` | `true` для учебного демо, `false` для обязательного входа |
| `MAX_ACTIVE_RUNS` | 8 одновременных выполнений |
| `RUN_TIMEOUT_SECONDS` | 180 секунд |
| `SSE_RETENTION` | 2000 событий на сессию |
| `LANGFUSE_*` | необязательная трассировка; пустые ключи отключают её |

Архитектура и границы модулей: [docs/agent-architecture.md](docs/agent-architecture.md). Требования и допущения: [docs/case.md](docs/case.md), [docs/rules.md](docs/rules.md). Реальный `.env`, SQLite-файлы, secrets и результаты сборок не коммитятся.
