"""Per-run GigaChat usage and its reference value in rubles."""

from __future__ import annotations

from contextlib import closing
from decimal import Decimal
from statistics import median
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent.persistence.store import Store

# The archived Max package was 1,950 RUB for 3 million tokens (until 2026-11-01).
MAX_MICRORUB_PER_TOKEN = 650

SCHEMA = """
    CREATE TABLE IF NOT EXISTS run_costs (
        run_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(id),
        accepted_at TEXT NOT NULL,
        model TEXT,
        estimated_tokens INTEGER NOT NULL,
        microrub_per_token INTEGER
    );
    CREATE INDEX IF NOT EXISTS run_costs_accepted ON run_costs(accepted_at DESC, run_id);
    CREATE TABLE IF NOT EXISTS llm_calls (
        id INTEGER PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES run_costs(run_id),
        prompt_tokens INTEGER,
        completion_tokens INTEGER,
        total_tokens INTEGER
    );
    CREATE INDEX IF NOT EXISTS llm_calls_run ON llm_calls(run_id);
"""


def accept_run(db, run_id, session_id, accepted_at, model, input_estimate, max_output):
    estimated_tokens = 0
    rate = 0
    if model:
        history = db.execute(
            """SELECT c.completion_tokens FROM llm_calls c JOIN run_costs r USING(run_id)
               WHERE r.model = ? AND c.completion_tokens IS NOT NULL
               ORDER BY c.id DESC LIMIT 31""",
            (model,),
        ).fetchall()
        expected_output = round(median(row[0] for row in history)) if history else max_output // 2
        estimated_tokens = input_estimate + min(expected_output, max_output)
        rate = MAX_MICRORUB_PER_TOKEN if model in ("GigaChat-2-Max", "GigaChat-Max") else None
    db.execute(
        """INSERT INTO run_costs
           (run_id, session_id, accepted_at, model, estimated_tokens, microrub_per_token)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (run_id, session_id, accepted_at, model, estimated_tokens, rate),
    )


class RunUsage:
    def __init__(self, store: Store, run_id: str):
        self.store = store
        self.run_id = run_id

    def begin_call(self) -> int:
        # Persist before dispatch. Cancellation, timeout or restart leaves an unknown usage.
        with closing(self.store.connect()) as db, db:
            return db.execute("INSERT INTO llm_calls(run_id) VALUES (?)", (self.run_id,)).lastrowid

    def record(self, call_id: int, usage: dict) -> None:
        def count(key):
            value = usage.get(key)
            return value if type(value) is int and 0 <= value <= 2**31 - 1 else None

        prompt, completion, total = map(
            count, ("prompt_tokens", "completion_tokens", "total_tokens")
        )
        if total is None and prompt is not None and completion is not None:
            total = prompt + completion
        with closing(self.store.connect()) as db, db:
            db.execute(
                """UPDATE llm_calls SET prompt_tokens=?, completion_tokens=?, total_tokens=?
                   WHERE id=? AND run_id=?""",
                (prompt, completion, total, call_id, self.run_id),
            )


def _rubles(tokens, rate):
    if rate is None:
        return None
    if tokens == 0:
        return "0"
    return str(Decimal(tokens * rate).scaleb(-6))


def recent_costs(db):
    rows = db.execute("""
        WITH recent AS (
            SELECT * FROM run_costs ORDER BY accepted_at DESC, run_id LIMIT 30
        )
        SELECT r.*,
               COALESCE(json_extract(s.snapshot, '$.active_run.run_id') = r.run_id AND
                        json_extract(s.snapshot, '$.active_run.status') IN ('queued','running'), 0)
                   AS pending,
               COUNT(c.id) AS calls, COUNT(c.total_tokens) AS reported_calls,
               COALESCE(SUM(c.total_tokens), 0) AS known_tokens
        FROM recent r JOIN sessions s ON s.id = r.session_id
        LEFT JOIN llm_calls c ON c.run_id=r.run_id
        GROUP BY r.run_id ORDER BY r.accepted_at DESC, r.run_id
    """)
    result = []
    for row in rows:
        item = dict(row)
        rate = item.pop("microrub_per_token")
        item["estimated_rub"] = _rubles(item["estimated_tokens"], rate)
        missing = item["calls"] - item["reported_calls"]
        # A partial sum is useful even when another generation never returned usage.
        item["known_rub"] = _rubles(item["known_tokens"], rate)
        item["final_rub"] = None if item["pending"] or missing else item["known_rub"]
        result.append(item)
    return result
