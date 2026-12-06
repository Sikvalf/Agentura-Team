import logging
import os

logger = logging.getLogger(__name__)


def callbacks() -> list:
    if not os.getenv("LANGFUSE_PUBLIC_KEY") or not os.getenv("LANGFUSE_SECRET_KEY"):
        return []
    try:
        from langfuse.langchain import CallbackHandler

        return [CallbackHandler()]
    except Exception:
        logger.warning("Langfuse callback unavailable", exc_info=False)
        return []


def flush() -> None:
    if not os.getenv("LANGFUSE_PUBLIC_KEY"):
        return
    try:
        from langfuse import get_client

        get_client().flush()
    except Exception:
        logger.warning("Langfuse flush unavailable", exc_info=False)
