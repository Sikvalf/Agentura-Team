from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    agent_db_path: str = "data/agent.sqlite3"
    agent_checkpoint_path: str = "data/checkpoints.sqlite3"
    mipt_database_path: str = "data/mipt/travelers.sqlite"
    mipt_documents_dir: str = "data/mipt/documents"
    cookie_secure: bool = False
    app_origin: str | None = None
    allow_guest_trips: bool = True
    max_active_runs: int = 8
    run_timeout_seconds: int = 180
    sse_retention: int = 2000

    mipt_understanding_mode: Literal["auto", "baseline"] = "auto"
    gigachat_credentials: SecretStr | None = None
    gigachat_scope: Literal["GIGACHAT_API_PERS", "GIGACHAT_API_B2B", "GIGACHAT_API_CORP"] = (
        "GIGACHAT_API_PERS"
    )
    gigachat_model: str = "GigaChat-3-Lightning"
    gigachat_ca_bundle_file: Path | None = None
