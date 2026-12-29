"""LangGraph orchestration for the deterministic MIPT travel agent."""

from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph

from agent.domain.mipt_dialogue import dialogue_context, follow_up
from agent.domain.mipt_models import MiptDecision, Understanding
from agent.domain.mipt_understanding import parse_user_request
from agent.integrations.gigachat import ExtractionUnavailable, GigaChatExtractor
from agent.observability.tracing import callbacks, flush
from agent.persistence.run_costs import RunUsage

logger = logging.getLogger(__name__)

active_runtime: ContextVar[Any] = ContextVar("mipt_agent_runtime")


class MiptGraphState(TypedDict, total=False):
    session_id: str
    run_id: str
    message_id: str
    text: str
    group_id: str | None
    trip_constraints: dict
    dialogue_context: dict
    understanding: dict
    decision: dict
    result: dict
    terminal: bool


class MiptAgentEngine:
    """Run understand → decide → execute without giving an LLM access to SQL."""

    def __init__(
        self,
        checkpoint_path: str,
        *,
        timeout_seconds: float = 120,
        extractor: GigaChatExtractor | None = None,
    ):
        self.checkpoint_path = checkpoint_path
        self.timeout_seconds = timeout_seconds
        self.extractor = extractor
        self._saver_context = None
        self.graph = None

    async def start(self) -> None:
        if self.graph is not None:
            return
        if self.checkpoint_path != ":memory:":
            Path(self.checkpoint_path).parent.mkdir(parents=True, exist_ok=True)
        self._saver_context = AsyncSqliteSaver.from_conn_string(self.checkpoint_path)
        saver = await self._saver_context.__aenter__()
        await saver.setup()
        builder = StateGraph(MiptGraphState)
        builder.add_node("understand_input", self._understand)
        builder.add_node("decide_next_action", self._decide)
        builder.add_node("execute_action", self._execute)
        builder.add_edge(START, "understand_input")
        builder.add_edge("understand_input", "decide_next_action")
        builder.add_edge("decide_next_action", "execute_action")
        builder.add_edge("execute_action", END)
        self.graph = builder.compile(checkpointer=saver)

    async def close(self) -> None:
        if self._saver_context is not None:
            await self._saver_context.__aexit__(None, None, None)
            self._saver_context = None
            self.graph = None
        await asyncio.to_thread(flush)

    async def run(self, runtime, session_id, run_id, text, message_id) -> None:
        if self.graph is None:
            await self.start()
        runtime_token = active_runtime.set(runtime)
        snapshot = runtime.snapshot(session_id)
        config = {
            "configurable": {"thread_id": run_id},
            "recursion_limit": 12,
            "callbacks": callbacks(),
            "metadata": {
                "session_id": session_id,
                "run_id": run_id,
                "langfuse_session_id": session_id,
            },
        }
        try:
            async with asyncio.timeout(self.timeout_seconds):
                await self.graph.ainvoke(
                    {
                        "session_id": session_id,
                        "run_id": run_id,
                        "text": text,
                        "message_id": message_id,
                        "group_id": snapshot.get("group_id"),
                        "trip_constraints": snapshot.get("trip_constraints", {}),
                        "dialogue_context": dialogue_context(snapshot),
                        "terminal": False,
                    },
                    config=config,
                    durability="sync",
                )
        finally:
            active_runtime.reset(runtime_token)

    async def _understand(self, state: MiptGraphState, config) -> dict:
        runtime = active_runtime.get()
        await runtime.progress(state["session_id"], state["run_id"], "Разбираю запрос")
        text, group_id = state["text"], state.get("group_id")
        context = state.get("dialogue_context", {})
        if self.extractor is None:
            result = follow_up(text, group_id, context) or parse_user_request(text, group_id)
        else:
            try:
                result = await self.extractor.extract(
                    text, group_id, context=context, usage=RunUsage(runtime.store, state["run_id"])
                )
            except ExtractionUnavailable:
                # Degrade to the deterministic parser instead of failing the request.
                logger.warning("GigaChat unavailable, falling back to the baseline parser")
                result = follow_up(text, group_id, context) or parse_user_request(text, group_id)
                result.provider_unavailable = True
        return {"understanding": result.model_dump(mode="json", exclude_unset=True)}

    async def _decide(self, state: MiptGraphState, config) -> dict:
        runtime = active_runtime.get()
        await runtime.progress(state["session_id"], state["run_id"], "Проверяю правила и данные")
        understanding = Understanding.model_validate(state["understanding"])
        if understanding.intent in {"direct_flight_query", "keep_offer"}:
            decision = MiptDecision(action="answer_catalog", rationale="Проверяю текущую поездку")
        elif understanding.intent == "info":
            decision = MiptDecision(
                action="answer_info", rationale="Ответ должен опираться на документы правил."
            )
        elif understanding.intent == "clarification":
            decision = MiptDecision(
                action="request_clarification", rationale="Не хватает контекста поездки."
            )
        else:
            decision = MiptDecision(
                action="plan_trip",
                rationale="Ограничения и стоимость рассчитываются детерминированным planner.",
            )
        return {"decision": decision.model_dump()}

    async def _execute(self, state: MiptGraphState) -> dict:
        runtime = active_runtime.get()
        decision = MiptDecision.model_validate(state["decision"])
        await runtime.progress(state["session_id"], state["run_id"], decision.rationale)
        result, constraints = await asyncio.to_thread(
            runtime.service.execute,
            state["text"],
            Understanding.model_validate(state["understanding"]),
            state.get("trip_constraints"),
        )
        data = result.model_dump(mode="json")
        await runtime.complete(state["session_id"], state["run_id"], data, constraints)
        return {"result": data, "terminal": True}
