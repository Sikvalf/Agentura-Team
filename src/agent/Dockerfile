FROM ghcr.io/astral-sh/uv:0.13.1 AS uv
FROM python:3.12.15-slim-bookworm AS builder
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY scripts/download_e5.py ./scripts/download_e5.py
RUN python scripts/download_e5.py
COPY src/agent ./src/agent
COPY scripts/import_mipt_data.py ./scripts/import_mipt_data.py
COPY data/mipt ./data/mipt
RUN uv sync --frozen --no-dev && .venv/bin/python scripts/import_mipt_data.py

FROM python:3.12.15-slim-bookworm AS runtime
WORKDIR /app
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --no-create-home app && mkdir -p /data && chown app:app /data
COPY --from=builder /app/.cache/e5 /app/.cache/e5
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/src/agent /app/src/agent
COPY --from=builder /app/data/mipt /app/data/mipt
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    MIPT_DATABASE_PATH=/app/data/mipt/travelers.sqlite \
    MIPT_DOCUMENTS_DIR=/app/data/mipt/documents
COPY deploy/certs/gigachat-root.pem /app/deploy/certs/gigachat-root.pem
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=5s --start-period=15s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)"
CMD ["uvicorn", "agent.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
