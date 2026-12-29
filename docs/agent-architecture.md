# Архитектура MIPT Travel Agent

## Контур запроса

```text
React → nginx → FastAPI → MiptRuntime → LangGraph
                                      ├─ understand: локальный parser или GigaChat
                                      ├─ decide: MiptDecision
                                      └─ execute: MiptTravelService
                                             ├─ TravelRulesRAG
                                             └─ MiptPlanner → MiptRepository → SQLite (RO)
```

`MiptRuntime` сохраняет сессию, сообщения, активный run, последний результат и историю последних 20 результатов. LangGraph пишет checkpoints в отдельную SQLite. Ответ попадает в состояние только после формирования типизированного `TripResult` или `InfoResult`.

## Модули

| Путь | Ответственность |
|---|---|
| `api/mipt_schemas.py` | Входные REST-модели и публичный snapshot |
| `application/mipt_runtime.py` | Сессии, runs, idempotency, SSE-сигналы, отмена и retry |
| `application/mipt_service.py` | Единая точка обработки info/clarification/planning |
| `domain/mipt_models.py` | Constraints, Understanding, Decision, TripResult, InfoResult |
| `domain/mipt_understanding.py` | Детерминированный baseline parser |
| `domain/mipt_validation.py` | Проверка ответа GigaChat по тексту до обновления сессии |
| `domain/mipt_dialogue.py` | Контекст последнего завершённого хода и короткие ответы на уточнения |
| `domain/mipt_planning.py` | Hard filters, soft ranking, бюджет, туры, escalation |
| `domain/mipt_rag.py` | Нумерованные правила и extractive ответы с источниками |
| `integrations/mipt_sqlite.py` | Параметризованный read-only доступ |
| `orchestration/mipt_graph.py` | LangGraph и checkpoints |
| `persistence/store.py` | Сессии, события и request receipts |

## Планировщик

1. Загружает группу, участников и preferences.
2. Объединяет профиль с явными overrides текущего запроса.
3. Отфильтровывает рейсы и отели по обязательным условиям.
4. Ранжирует допустимые варианты по профильным предпочтениям.
5. Перебирает сочетания flight × hotel и выбирает лучшее в пределах бюджета.
6. Проверяет пакетные туры: перелёт + трансфер, бюджет, отель и правило ≤10%.
7. Формирует исход, объяснение, price breakdown, issues и applied rules.

При отсутствии допустимой сборки planner различает `clarification` и явный `rejection`. Visa/детские риски дают `escalation`; `confirmation_requested` не обходит ручную проверку.

## Хранение

- `data/mipt/travelers.sqlite`: предметные CSV после импорта, подключается с `mode=ro`.
- `data/agent.sqlite3`: snapshots, сообщения, события и idempotency keys.
- `data/checkpoints.sqlite3`: состояние узлов LangGraph.

После перезапуска активные runs помечаются `interrupted`. Повторный POST с прежним idempotency key возвращает сохранённый ответ и не создаёт второй run. Поздний результат старого run не записывается поверх нового.

## Расширение LLM

Узел `understand` использует GigaChat при наличии ключа либо локальный parser
в режиме `baseline`. Оба варианта возвращают `Understanding` с явно переданными
изменениями. Сервис объединяет их с состоянием поездки, а runtime сохраняет итоговые
условия вместе с результатом под текущим run. При смене группы ранее введённые условия сбрасываются.
Выбор ID и расчёт стоимости выполняет planner.

Контекст строится из снимка текущей сессии. При смене группы очищаются результат и
условия, поэтому предыдущая переписка не попадает в новый запрос. GigaChat получает
контекст как данные пользовательского сообщения. Для прогноза стоимости используется
тот же формат. Проверка наличия прямого рейса запускает planner с временным
ограничением и не меняет сохранённые условия. Общие вопросы о правилах идут в RAG.

## Развёртывание

Dockerfile агента выполняет импорт CSV на этапе сборки. Runtime использует non-root user и read-only filesystem; изменяется только volume `/data`. nginx отдаёт production React build и проксирует `/api`, `/docs`, `/health` и SSE. Langfuse необязателен и не влияет на предметный результат.
