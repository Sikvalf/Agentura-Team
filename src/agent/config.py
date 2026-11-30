from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    agent_db_path: str = "data/agent.sqlite3"
    agent_checkpoint_path: str = "data/checkpoints.sqlite3"
    mipt_database_path: str = "data/mipt/travelers.sqlite"
    mipt_documents_dir: str = "data/mipt/documents"
    cookie_secure: bool = False
    max_active_runs: int = 8
    run_timeout_seconds: int = 180
    sse_retention: int = 2000
