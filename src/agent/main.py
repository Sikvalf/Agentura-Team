import asyncio
import json
import logging
import re
import secrets
from contextlib import asynccontextmanager, closing

from fastapi import Body, FastAPI, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

from agent.api.accounts import accounts_router
from agent.api.mipt_schemas import (
    CreateSessionInput,
    GroupInput,
    MessageInput,
    RunAccepted,
    SessionSnapshot,
)
from agent.application.mipt_runtime import MiptRuntime, reject
from agent.application.mipt_service import MiptTravelService
from agent.config import Settings
from agent.domain import DomainError
from agent.domain.mipt_models import TripConstraints
from agent.integrations.gigachat import GigaChatExtractor
from agent.integrations.mipt_sqlite import GroupNotFoundError, MiptDataError
from agent.orchestration.mipt_graph import MiptAgentEngine
from agent.persistence.accounts import SESSION_COOKIE, Accounts
from agent.persistence.store import Store, identifier

logging.basicConfig(level=logging.INFO)


def create_app(settings=None, service=None, engine=None):
    settings = settings or Settings()
    service = service or MiptTravelService(settings.mipt_database_path, settings.mipt_documents_dir)
    if engine is None:
        extractor = None
        credentials = settings.gigachat_credentials
        if (
            settings.mipt_understanding_mode == "auto"
            and credentials
            and credentials.get_secret_value()
        ):
            extractor = GigaChatExtractor(
                credentials.get_secret_value(),
                settings.gigachat_scope,
                settings.gigachat_model,
                settings.gigachat_ca_bundle_file,
            )
        engine = MiptAgentEngine(
            settings.agent_checkpoint_path,
            timeout_seconds=settings.run_timeout_seconds,
            extractor=extractor,
        )
    store = Store(settings.agent_db_path, settings.sse_retention)
    accounts = Accounts(store)
    runtime = MiptRuntime(store, service, engine, settings)

    @asynccontextmanager
    async def lifespan(app):
        await store.start()
        accounts.start()
        await engine.start()
        yield
        await runtime.close()
        await engine.close()

    app = FastAPI(title="Агентура — MIPT Travel Agent API", version="2.0.0", lifespan=lifespan)
    app.state.runtime = runtime
    app.include_router(accounts_router(accounts, runtime, settings))

    @app.middleware("http")
    async def browser_identity(request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            allowed_origin = settings.app_origin or str(request.base_url)
            if request.headers.get("sec-fetch-site") == "cross-site" or (
                origin and origin.rstrip("/") != allowed_origin.rstrip("/")
            ):
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": {
                            "code": "ORIGIN_REJECTED",
                            "message": "Источник запроса не разрешён",
                            "retryable": False,
                        }
                    },
                )
        token = request.cookies.get(SESSION_COOKIE, "")
        request.state.account_token = token if re.fullmatch(r"[0-9a-f]{64}", token) else None
        request.state.user = (
            await run_in_threadpool(accounts.user_for, token)
            if request.state.account_token
            else None
        )
        browser_token = request.cookies.get("travel_browser", "")
        fresh = not re.fullmatch(r"[0-9a-f]{64}", browser_token)
        browser_owner = secrets.token_hex(32) if fresh else browser_token
        user = request.state.user
        request.state.owner = user["id"] if user else browser_owner
        if request.url.path.rstrip("/") == "/api/v1/sessions" or request.url.path.startswith(
            "/api/v1/sessions/"
        ):
            if user is None and (token or not settings.allow_guest_trips):
                return JSONResponse(
                    {"error": {"code": "AUTH_REQUIRED", "message": "Войдите в аккаунт"}},
                    status_code=401,
                    headers={"Cache-Control": "no-store"},
                )
        response = await call_next(request)
        if fresh and settings.allow_guest_trips and not user:
            response.set_cookie(
                "travel_browser",
                browser_owner,
                httponly=True,
                secure=settings.cookie_secure,
                samesite="strict",
                max_age=31536000,
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(DomainError)
    async def domain_error(request, exc):
        return JSONResponse(
            status_code=exc.status,
            content={
                "error": {
                    "code": exc.code,
                    "message": str(exc),
                    "retryable": False,
                    "field_errors": [],
                },
                "request_id": identifier("req"),
            },
        )

    @app.exception_handler(GroupNotFoundError)
    async def unknown_group(request, exc):
        return JSONResponse(
            status_code=404,
            content={
                "error": {
                    "code": "GROUP_NOT_FOUND",
                    "message": str(exc),
                    "retryable": False,
                    "field_errors": [],
                },
                "request_id": identifier("req"),
            },
        )

    @app.exception_handler(MiptDataError)
    async def unavailable_data(request, exc):
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "MIPT_DATA_UNAVAILABLE",
                    "message": str(exc),
                    "retryable": False,
                    "field_errors": [],
                },
                "request_id": identifier("req"),
            },
        )

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        errors = [
            {"field": ".".join(map(str, error["loc"])), "message": error["msg"]}
            for error in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Проверьте поля запроса",
                    "retryable": False,
                    "field_errors": errors,
                },
                "request_id": identifier("req"),
            },
        )

    def owned(request, sid):
        return runtime.snapshot(sid, request.state.owner)

    async def perform(request, key, body, operation, status=200):
        result, code = await runtime.idempotent(
            request.state.owner, key, request.url.path, body, operation, status
        )
        return JSONResponse(result, status_code=code)

    @app.get("/health")
    async def health():
        with closing(service.repository.connect()) as db:
            db.execute("SELECT 1").fetchone()
        return {"status": "ok"}

    @app.get("/api/v1/meta")
    async def meta():
        return await runtime.meta()

    @app.get("/api/v1/constraints/schema", include_in_schema=False)
    async def constraints_schema():
        return TripConstraints.model_json_schema()

    @app.post("/api/v1/sessions", status_code=201)
    async def create_session(
        request: Request,
        body: CreateSessionInput | None = Body(default=None),
        key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
    ):
        data = body.model_dump(exclude_unset=True) if body else {}
        return await perform(
            request,
            key,
            data,
            lambda: runtime.create_session(
                request.state.owner,
                data.get("group_id", (request.state.user or {}).get("default_group_id")),
            ),
            201,
        )

    @app.get("/api/v1/sessions")
    async def sessions(request: Request, cursor: str | None = None):
        with closing(store.connect()) as db:
            rows = db.execute(
                "SELECT snapshot FROM sessions WHERE owner=? ORDER BY updated_at DESC,id DESC",
                (request.state.owner,),
            ).fetchall()
        snapshots = [json.loads(row["snapshot"]) for row in rows]
        start = (
            next((i + 1 for i, item in enumerate(snapshots) if item["session"]["id"] == cursor), 0)
            if cursor
            else 0
        )
        page = snapshots[start : start + 20]
        return {
            "sessions": [
                {
                    **item["session"],
                    "group_id": item["group_id"],
                    "active_run": item["active_run"],
                    "estimated_total_price_rub": (item.get("result") or {}).get(
                        "estimated_total_price_rub"
                    ),
                }
                for item in page
            ],
            "cursor": page[-1]["session"]["id"] if len(snapshots) > start + 20 else None,
        }

    @app.get("/api/v1/sessions/{sid}", response_model=SessionSnapshot)
    async def session(sid: str, request: Request):
        return runtime.public(owned(request, sid))

    @app.patch("/api/v1/sessions/{sid}/group", response_model=SessionSnapshot)
    async def set_group(
        sid: str,
        request: Request,
        body: GroupInput,
        key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
    ):
        owned(request, sid)

        async def action():
            return await runtime.set_group(sid, body.group_id)

        return await perform(request, key, body.model_dump(), action)

    @app.get("/api/v1/sessions/{sid}/messages")
    async def messages(sid: str, request: Request, before: str | None = None):
        items = owned(request, sid)["messages"]
        end = (
            next((i for i, message in enumerate(items) if message["id"] == before), len(items))
            if before
            else len(items)
        )
        page = items[max(0, end - 50) : end]
        return {"messages": page, "before": page[0]["id"] if end > 50 else None}

    @app.post("/api/v1/sessions/{sid}/messages", response_model=RunAccepted, status_code=202)
    async def message(
        sid: str,
        request: Request,
        body: MessageInput,
        key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
    ):
        owned(request, sid)
        return await perform(
            request,
            key,
            body.model_dump(),
            lambda: runtime.launch(sid, body.text, group_id=body.group_id),
            202,
        )

    @app.post("/api/v1/sessions/{sid}/runs/{run_id}/cancel")
    async def cancel(
        sid: str,
        run_id: str,
        request: Request,
        key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
    ):
        snapshot = owned(request, sid)

        async def action():
            if not snapshot["active_run"] or snapshot["active_run"]["run_id"] != run_id:
                reject("NOT_FOUND", "Выполнение не найдено", 404)
            runtime.cancel_task(sid)
            if snapshot["active_run"]["status"] in ("queued", "running"):
                await runtime.finish(sid, run_id, "cancelled")
            return {"run_id": run_id, "status": "cancelled"}

        return await perform(request, key, {}, action)

    @app.post("/api/v1/sessions/{sid}/runs/{run_id}/retry", status_code=202)
    async def retry(
        sid: str,
        run_id: str,
        request: Request,
        key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
    ):
        snapshot = owned(request, sid)

        async def action():
            old = snapshot["active_run"]
            if (
                not old
                or old["run_id"] != run_id
                or old["status"] not in ("failed", "interrupted", "cancelled")
            ):
                reject("RUN_NOT_RETRYABLE", "Выполнение нельзя повторить")
            return await runtime.launch(sid, old["text"], old["message_id"], snapshot["group_id"])

        return await perform(request, key, {}, action, 202)

    @app.get("/api/v1/sessions/{sid}/events")
    async def events(
        sid: str,
        request: Request,
        after: int = Query(default=0, ge=0),
        last_event_id: int | None = Header(default=None, ge=0),
    ):
        owned(request, sid)

        async def stream():
            position = last_event_id if last_event_id is not None else after
            while not await request.is_disconnected():
                if request.state.account_token and not await run_in_threadpool(
                    accounts.user_for, request.state.account_token
                ):
                    return
                signal = runtime.signals.setdefault(sid, asyncio.Event())
                signal.clear()
                first, last = store.event_bounds(sid)
                if first is not None and (position < first - 1 or position > last):
                    position = last
                    yield f"id: {position}\nevent: sync.required\ndata: {{}}\n\n"
                    continue
                rows = store.events(sid, position)
                if rows:
                    for row in rows:
                        position = row["id"]
                        payload = json.loads(row["payload"])
                        if row["kind"] == "state.updated":
                            payload = runtime.public(runtime.snapshot(sid))
                        yield (
                            f"id: {position}\nevent: {row['kind']}\n"
                            f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                        )
                else:
                    yield ": heartbeat\n\n"
                    try:
                        await asyncio.wait_for(signal.wait(), 15)
                    except TimeoutError:
                        pass

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


app = create_app()
