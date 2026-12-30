import asyncio
import copy
import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from agent.persistence import run_costs


def identifier(prefix):
    return f"{prefix}_{uuid.uuid4().hex}"


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path, retention=2000):
        self.path = path
        self.retention = max(1, retention)
        self.lock = asyncio.Lock()

    def connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    async def start(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, updated_at TEXT NOT NULL,
                    snapshot TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_owner ON sessions(owner, updated_at);
                CREATE TABLE IF NOT EXISTS events (
                    session_id TEXT NOT NULL REFERENCES sessions(id), id INTEGER NOT NULL,
                    kind TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(session_id,id)
                );
                CREATE TABLE IF NOT EXISTS requests (
                    owner TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL,
                    response TEXT NOT NULL, status INTEGER NOT NULL,
                    PRIMARY KEY(owner,key)
                );
                PRAGMA user_version=1;
            """)
            db.executescript(run_costs.SCHEMA)
            for row in db.execute("SELECT id,snapshot FROM sessions").fetchall():
                snapshot = json.loads(row["snapshot"])
                run = snapshot.get("active_run")
                if run and run["status"] in ("queued", "running"):
                    run["status"] = "interrupted"
                    run["description"] = "Backend перезапущен. Выполнение можно повторить."
                    for message in snapshot["messages"]:
                        if (
                            message.get("run_id") == run["run_id"]
                            and message["role"] == "assistant"
                        ):
                            message["status"] = "interrupted"
                    self.write(db, snapshot, [("run.updated", run)])

    def read(self, db, session_id, owner=None):
        query = "SELECT snapshot FROM sessions WHERE id=?"
        args = [session_id]
        if owner is not None:
            query += " AND owner=?"
            args.append(owner)
        row = db.execute(query, args).fetchone()
        return json.loads(row["snapshot"]) if row else None

    def create(self, db, owner, snapshot):
        session = snapshot["session"]
        db.execute(
            "INSERT INTO sessions VALUES (?,?,?,?)",
            (session["id"], owner, session["updated_at"], json.dumps(snapshot)),
        )

    def write(self, db, snapshot, events=()):
        snapshot["state_version"] += 1
        snapshot["session"]["updated_at"] = timestamp()
        entries = list(events)
        entries.append(("state.updated", {"state_version": snapshot["state_version"]}))
        for kind, payload in entries:
            snapshot["last_event_id"] += 1
            db.execute(
                "INSERT INTO events VALUES (?,?,?,?)",
                (
                    snapshot["session"]["id"],
                    snapshot["last_event_id"],
                    kind,
                    json.dumps(copy.deepcopy(payload), ensure_ascii=False),
                ),
            )
        db.execute(
            "DELETE FROM events WHERE session_id=? AND id<=?",
            (snapshot["session"]["id"], snapshot["last_event_id"] - self.retention),
        )
        db.execute(
            "UPDATE sessions SET updated_at=?,snapshot=? WHERE id=?",
            (
                snapshot["session"]["updated_at"],
                json.dumps(snapshot, ensure_ascii=False),
                snapshot["session"]["id"],
            ),
        )

    def events(self, session_id, after):
        with closing(self.connect()) as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT id,kind,payload FROM events WHERE session_id=? AND id>? ORDER BY id LIMIT 100",
                    (session_id, after),
                )
            ]

    def event_bounds(self, session_id):
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT MIN(id),MAX(id) FROM events WHERE session_id=?", (session_id,)
            ).fetchone()
            return row[0], row[1]
