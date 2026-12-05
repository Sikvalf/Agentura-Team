# Правила реализации команды

## Безопасность и достоверность

- Доступ к предметной SQLite только read-only через `MiptRepository`.
- Все SQL-запросы параметризованы. Пользовательский текст и LLM не формируют SQL.
- Реальный `.env`, секреты, рабочие БД и checkpoints не попадают в Git.
- Стоимость, фильтрация и выбор ID выполняются детерминированным Python-кодом.
- Неизвестное значение остаётся неизвестным; оно не заменяется нулём или выдуманным правилом.
- Жёсткие ограничения не ослабляются автоматически.
- Противоречие в reference отмечается как `known_data_issue`. После снижения бюджета можно показать раздельный вариант в пределах прежнего лимита с условием `budget_condition`. Действующий лимит меняется после явно заданного пользователем бюджета.

## Архитектура

- FastAPI + Pydantic для REST и публичных контрактов.
- LangGraph для `understand → decide → execute` и checkpoints.
- Детерминированный baseline не требует LLM. GigaChat-extractor возвращает тот же `Understanding`.
- SQLite разделена на предметные данные, состояние приложения и checkpoints.
- React только отображает серверный результат и не рассчитывает стоимость.
- nginx объединяет UI и API на порту 8080.

## Обязательные проверки изменений

```sh
python3 scripts/import_mipt_data.py
uv run python -m pytest tests/agent
uv run ruff check src/agent tests/agent scripts
uv run ruff format --check src/agent tests/agent scripts
PYTHONPATH=src uv run python scripts/run_mipt_qa.py --output /tmp/mipt-qa-report.json
cd src/frontend && npm test && npm run build
```

Перед сдачей дополнительно проверяются `docker compose config`, сборка образов и реальный HTTP smoke. Изменение planner должно сопровождаться QA-отчётом; нельзя удалять или переписывать неудобный кейс ради метрики.

## Git

Работа ведётся в `feature/mipt-core`. Push, merge в `main` и теги выполняются только после явного решения команды. Каждый коммит должен оставлять проект запускаемым.
