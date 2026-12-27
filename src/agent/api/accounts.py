from contextlib import closing
from typing import Annotated

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agent.domain import DomainError
from agent.persistence.accounts import SESSION_COOKIE, SESSION_TTL
from agent.persistence.run_costs import recent_costs

Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        max_length=254,
        pattern=r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~\-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$",
    ),
]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Email
    password: str = Field(min_length=1, max_length=128, repr=False)


class Registration(Credentials):
    password: str = Field(min_length=15, max_length=128, repr=False)
    display_name: DisplayName


class ProfileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: DisplayName
    default_group_id: str | None = Field(default=None, pattern=r"^G-[0-9]{4}$")


def current_user(request):
    user = request.state.user
    if user is None:
        raise DomainError("AUTH_REQUIRED", "Войдите в аккаунт", 401)
    return user


def accounts_router(accounts, runtime, settings):
    router = APIRouter(prefix="/api/v1")

    def sign_in(request, response, user):
        token = accounts.open_session(user["id"], request.state.account_token)
        response.set_cookie(
            SESSION_COOKIE,
            token,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="strict",
            max_age=SESSION_TTL,
        )
        return {"user": user}

    @router.get("/auth/me")
    def me(request: Request, response: Response):
        if request.state.account_token and not request.state.user:
            response.delete_cookie(
                SESSION_COOKIE, httponly=True, secure=settings.cookie_secure, samesite="strict"
            )
        return {"user": request.state.user, "guest_trips_enabled": settings.allow_guest_trips}

    @router.post("/auth/register", status_code=201)
    def register(body: Registration, request: Request, response: Response):
        accounts.throttle(body.email)
        user = accounts.register(body.email, body.password, body.display_name)
        return sign_in(request, response, user)

    @router.post("/auth/login")
    def login(body: Credentials, request: Request, response: Response):
        accounts.throttle(body.email)
        return sign_in(request, response, accounts.authenticate(body.email, body.password))

    @router.post("/auth/logout", status_code=204)
    def logout(request: Request, response: Response):
        accounts.logout(request.state.account_token)
        response.delete_cookie(
            SESSION_COOKIE, httponly=True, secure=settings.cookie_secure, samesite="strict"
        )

    @router.put("/profile")
    def profile(body: ProfileInput, request: Request):
        user = current_user(request)
        if body.default_group_id:
            runtime.service.repository.get_group(body.default_group_id)
        return {
            "user": accounts.update_profile(user["id"], body.display_name, body.default_group_id)
        }

    @router.get("/admin/diagnostics")
    async def diagnostics(request: Request):
        if current_user(request)["role"] != "admin":
            raise DomainError("ADMIN_REQUIRED", "Доступ только для администраторов", 403)
        meta = await runtime.meta()
        with closing(accounts.store.connect()) as db:
            users = db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
            sessions = db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            costs = recent_costs(db)
            latest = db.execute(
                """
                SELECT id AS session_id, updated_at,
                    json_extract(snapshot, '$.group_id') AS group_id,
                    json_extract(snapshot, '$.active_run.run_id') AS run_id,
                    json_extract(snapshot, '$.active_run.status') AS status,
                    json_extract(snapshot, '$.result.outcome_type') AS outcome
                FROM sessions
                ORDER BY updated_at DESC, id DESC LIMIT 30
                """,
            ).fetchall()
        return {
            "accounts": users,
            "sessions": sessions,
            "planning_mode": meta["planning_mode"],
            "llm_configured": meta["llm_configured"],
            "run_costs": costs,
            "recent_sessions": [dict(row) for row in latest],
        }

    return router
