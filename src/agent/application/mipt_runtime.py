"""Session runtime for the MIPT agent, reusing the hackathon persistence layer."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
from contextlib import closing
from contextvars import ContextVar

from agent.domain import DomainError
from agent.domain.mipt_dialogue import dialogue_context, follow_up, model_input
from agent.persistence.run_costs import accept_run
from agent.persistence.store import identifier, timestamp

logger = logging.getLogger(__name__)
request_context: ContextVar[tuple | None] = ContextVar("mipt_request_context", default=None)


def reject(code, message, status=409):
    raise DomainError(code, message, status)


class MiptRuntime:
    def __init__(self, store, service, engine, settings):
        self.store = store
        self.service = service
        self.engine = engine
        self.settings = settings
        self.tasks = {}
        self.request_locks = {}
        self.signals = {}

    async def meta(self):
        capabilities = self.service.capabilities()
        return {
            **capabilities,
            "group_details": self.service.repository.list_groups(),
            "llm_configured": getattr(self.engine, "extractor", None) is not None,
            "planning_mode": "deterministic",
            "starter_prompts": [
                "Подбери поездку в Стамбул на 5 ночей, бюджет до 180000 рублей.",
                "Можно ли бесплатно отменить отель после бронирования?",
                "Добавь бесплатную отмену и пересобери вариант.",
            ],
        }

    def snapshot(self, session_id, owner=None):
        with closing(self.store.connect()) as db:
            result = self.store.read(db, session_id, owner)
        if result is None:
            reject("NOT_FOUND", "Сессия не найдена", 404)
        return result

    def public(self, snapshot):
        result = copy.deepcopy(snapshot)
        result.pop("trip_constraints", None)
        all_messages = result["messages"]
        result["messages"] = all_messages[-50:]
        result["messages_before"] = all_messages[-51]["id"] if len(all_messages) > 50 else None
        result["allowed_actions"] = {
            "send_message": True,
            "change_group": True,
            "requires_manual_review": bool(
                result.get("result") and result["result"].get("requires_manual_review")
            ),
        }
        return result

    async def context(self, session_id):
        return {**self.snapshot(session_id), "capabilities": self.service.capabilities()}

    async def create_session(self, owner, group_id=None):
        if group_id:
            self.service.repository.get_group(group_id)
        sid = identifier("s")
        snapshot = {
            "session": {
                "id": sid,
                "title": "Новая поездка",
                "created_at": timestamp(),
                "updated_at": timestamp(),
            },
            "group_id": group_id,
            "messages": [],
            "active_run": None,
            "result": None,
            "results": [],
            "state_version": 0,
            "last_event_id": 0,
        }
        async with self.store.lock:
            with closing(self.store.connect()) as db, db:
                self.store.create(db, owner, snapshot)
                self.save_receipt(db, self.public(snapshot), 201)
        return self.public(snapshot)

    async def edit(
        self, sid, change, run_id=None, events=(), receipt=None, receipt_status=200, on_write=None
    ):
        async with self.store.lock:
            with closing(self.store.connect()) as db, db:
                snapshot = self.store.read(db, sid)
                if snapshot is None:
                    reject("NOT_FOUND", "Сессия не найдена", 404)
                if run_id and (
                    not snapshot["active_run"]
                    or snapshot["active_run"]["run_id"] != run_id
                    or snapshot["active_run"]["status"] not in ("queued", "running")
                ):
                    raise asyncio.CancelledError("Выполнение заменено")
                change(snapshot)
                self.store.write(db, snapshot, events)
                if on_write is not None:
                    on_write(db)
                if receipt is not None:
                    self.save_receipt(
                        db,
                        receipt(snapshot) if callable(receipt) else receipt,
                        receipt_status,
                    )
        self.signals.setdefault(sid, asyncio.Event()).set()
        return snapshot

    async def idempotent(self, owner, key, path, body, operation, status=200):
        digest = hashlib.sha256(json.dumps([path, body], sort_keys=True).encode()).hexdigest()
        async with self.request_locks.setdefault(owner, asyncio.Lock()):
            with closing(self.store.connect()) as db:
                row = db.execute(
                    "SELECT * FROM requests WHERE owner=? AND key=?", (owner, key)
                ).fetchone()
            if row:
                if row["digest"] != digest:
                    reject("IDEMPOTENCY_CONFLICT", "Ключ использован с другими параметрами")
                return json.loads(row["response"]), row["status"]
            token = request_context.set((owner, key, digest))
            try:
                result = await operation()
            finally:
                request_context.reset(token)
            async with self.store.lock:
                with closing(self.store.connect()) as db, db:
                    db.execute(
                        "INSERT OR IGNORE INTO requests VALUES (?,?,?,?,?)",
                        (owner, key, digest, json.dumps(result, ensure_ascii=False), status),
                    )
            return result, status

    def save_receipt(self, db, result, status):
        context = request_context.get()
        if context:
            owner, key, digest = context
            db.execute(
                "INSERT OR IGNORE INTO requests VALUES (?,?,?,?,?)",
                (owner, key, digest, json.dumps(result, ensure_ascii=False), status),
            )

    async def set_group(self, sid, group_id):
        group = self.service.repository.get_group(group_id) if group_id else None
        changed = False

        def change(snapshot):
            nonlocal changed
            if snapshot["group_id"] == group_id:
                return
            changed = True
            snapshot["group_id"] = group_id
            snapshot["result"] = None
            snapshot.pop("trip_constraints", None)
            snapshot["active_run"] = None
            snapshot["session"]["title"] = (
                f"Поездка: {group['destination']}" if group else "Новая поездка"
            )

        updated = await self.edit(sid, change, receipt=self.public)
        if changed:
            self.cancel_task(sid)
        return self.public(updated)

    def cancel_task(self, sid):
        task = self.tasks.get(sid)
        if task and not task.done():
            task.cancel()

    async def launch(self, sid, text, message_id=None, group_id=None):
        if (
            sum(not task.done() for key, task in self.tasks.items() if key != sid)
            >= self.settings.max_active_runs
        ):
            reject("RUN_LIMIT", "Слишком много выполняющихся запросов", 429)
        if group_id:
            self.service.repository.get_group(group_id)
        run_id = identifier("r")
        user_id = message_id or identifier("m")
        run = {
            "run_id": run_id,
            "status": "queued",
            "description": "Запрос принят",
            "message_id": user_id,
            "text": text,
        }

        context = {}
        extractor = getattr(self.engine, "extractor", None)

        def change(snapshot):
            nonlocal extractor
            previous = snapshot.get("active_run")
            if previous and previous["status"] in ("queued", "running"):
                for message in snapshot["messages"]:
                    if (
                        message.get("run_id") == previous["run_id"]
                        and message["role"] == "assistant"
                    ):
                        message["status"] = "interrupted"
            if group_id and snapshot.get("group_id") != group_id:
                snapshot["group_id"] = group_id
                snapshot["result"] = None
                snapshot.pop("trip_constraints", None)
            context.update(dialogue_context(snapshot))
            if extractor and follow_up(text, snapshot["group_id"], context) is not None:
                extractor = None
            snapshot["active_run"] = run
            if not message_id:
                snapshot["messages"].append(
                    {
                        "id": user_id,
                        "role": "user",
                        "text": text,
                        "status": "completed",
                        "created_at": timestamp(),
                    }
                )
                if snapshot["session"]["title"] == "Новая поездка":
                    snapshot["session"]["title"] = text[:80]

        def save_forecast(db):
            accept_run(
                db,
                run_id,
                sid,
                timestamp(),
                extractor.model if extractor else None,
                extractor.estimate_input_tokens(model_input(text, context)) if extractor else 0,
                extractor.max_output_tokens if extractor else 0,
            )

        await self.edit(
            sid,
            change,
            events=[("run.updated", run)],
            receipt={"message_id": user_id, "run_id": run_id, "status": "queued"},
            receipt_status=202,
            on_write=save_forecast,
        )
        self.cancel_task(sid)
        self.tasks[sid] = asyncio.create_task(self.execute(sid, run_id, text, user_id))
        return {"message_id": user_id, "run_id": run_id, "status": "queued"}

    async def execute(self, sid, run_id, text, message_id):
        try:
            async with asyncio.timeout(self.settings.run_timeout_seconds):
                await self.engine.run(self, sid, run_id, text, message_id)
        except asyncio.CancelledError:
            try:
                await self.finish(sid, run_id, "cancelled")
            except asyncio.CancelledError:
                pass
        except Exception as exc:
            logger.exception("MIPT agent run failed: %s", run_id)
            message = (
                str(exc)
                if isinstance(exc, DomainError)
                else "Не удалось завершить запрос. Можно повторить."
            )
            try:
                await self.assistant(sid, run_id, message)
                await self.finish(sid, run_id, "failed")
            except asyncio.CancelledError:
                pass

    async def finish(self, sid, run_id, status):
        def change(snapshot):
            snapshot["active_run"]["status"] = status

        await self.edit(
            sid, change, run_id, [("run.updated", {"run_id": run_id, "status": status})]
        )

    async def progress(self, sid, run_id, label):
        def change(snapshot):
            snapshot["active_run"].update(status="running", description=label)

        await self.edit(
            sid,
            change,
            run_id,
            [("run.updated", {"run_id": run_id, "status": "running", "description": label})],
        )

    async def complete(self, sid, run_id, result, constraints=None):
        text = result.get("decision_rationale") or result.get("answer") or "Запрос обработан."
        message = {
            "id": identifier("m"),
            "role": "assistant",
            "run_id": run_id,
            "text": text,
            "status": "completed",
            "outcome_type": result["outcome_type"],
            "created_at": timestamp(),
        }

        def change(snapshot):
            snapshot["result"] = result
            if constraints is not None:
                snapshot["trip_constraints"] = constraints
            # Commit the result, constraints and terminal status together.
            snapshot["active_run"]["status"] = "completed"
            snapshot["results"] = [*snapshot.get("results", []), {"run_id": run_id, **result}][-20:]
            snapshot["messages"].append(message)

        await self.edit(
            sid,
            change,
            run_id,
            [
                ("message.updated", message),
                ("run.updated", {"run_id": run_id, "status": "completed"}),
            ],
        )

    async def assistant(self, sid, run_id, text):
        message = {
            "id": identifier("m"),
            "role": "assistant",
            "run_id": run_id,
            "text": text,
            "status": "completed",
            "created_at": timestamp(),
        }
        await self.edit(
            sid, lambda s: s["messages"].append(message), run_id, [("message.updated", message)]
        )

    async def close(self):
        for task in self.tasks.values():
            task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
