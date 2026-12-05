from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateSessionInput(Input):
    group_id: str | None = Field(default=None, max_length=32)


class GroupInput(Input):
    group_id: str | None = Field(min_length=1, max_length=32)


class MessageInput(Input):
    text: str = Field(min_length=1, max_length=12000)
    group_id: str | None = Field(default=None, max_length=32)


class RunAccepted(BaseModel):
    message_id: str
    run_id: str
    status: Literal["queued"]


class SessionSnapshot(BaseModel):
    session: dict[str, Any]
    group_id: str | None
    messages: list[dict[str, Any]]
    messages_before: str | None = None
    active_run: dict[str, Any] | None
    result: dict[str, Any] | None
    results: list[dict[str, Any]]
    allowed_actions: dict[str, Any]
    state_version: int
    last_event_id: int
