import hashlib
import secrets
import time
from contextlib import closing
from threading import BoundedSemaphore

from agent.domain import DomainError
from agent.persistence.store import Store, identifier, timestamp

SESSION_COOKIE = "travel_account"
SESSION_TTL = 7 * 24 * 60 * 60
_PASSWORD_SLOTS = BoundedSemaphore(4)
_PUBLIC_FIELDS = ("id", "email", "display_name", "default_group_id", "role")


def _password_hash(password, salt):
    if not _PASSWORD_SLOTS.acquire(blocking=False):
        raise DomainError("AUTH_THROTTLED", "Слишком много попыток. Повторите позже.", 429)
    try:
        return hashlib.scrypt(
            password.encode(), salt=salt, n=2**15, r=8, p=3, dklen=32, maxmem=64 * 1024**2
        )
    finally:
        _PASSWORD_SLOTS.release()


def _digest(token):
    return hashlib.sha256(token.encode()).digest()


class Accounts:
    def __init__(self, store: Store):
        self.store = store

    def start(self):
        with closing(self.store.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    default_group_id TEXT,
                    role TEXT NOT NULL CHECK(role IN ('traveler', 'admin')),
                    password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS account_sessions (
                    digest BLOB PRIMARY KEY,
                    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS account_sessions_expiry ON account_sessions(expires_at);
                CREATE TABLE IF NOT EXISTS auth_attempts (
                    email_digest BLOB NOT NULL, attempted_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS auth_attempts_time ON auth_attempts(attempted_at);
            """)

    def throttle(self, email):
        now = int(time.time())
        with closing(self.store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM auth_attempts WHERE attempted_at <= ?", (now - 300,))
            totals = db.execute(
                """
                SELECT COUNT(CASE WHEN attempted_at > ? THEN 1 END),
                       COUNT(CASE WHEN email_digest = ? THEN 1 END)
                FROM auth_attempts
                """,
                (now - 60, _digest(email)),
            ).fetchone()
            if totals[0] >= 60 or totals[1] >= 8:
                raise DomainError("AUTH_THROTTLED", "Слишком много попыток. Повторите позже.", 429)
            db.execute("INSERT INTO auth_attempts VALUES (?, ?)", (_digest(email), now))

    def register(self, email, password, name, *, role="traveler"):
        salt = secrets.token_bytes(16)
        password_hash = _password_hash(password, salt)
        user_id = identifier("acct")
        with closing(self.store.connect()) as db, db:
            row = db.execute(
                """
                INSERT INTO accounts
                    (id, email, display_name, role, password_salt, password_hash, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(email) DO NOTHING
                RETURNING id, email, display_name, default_group_id, role
                """,
                (user_id, email, name, role, salt, password_hash, timestamp()),
            ).fetchone()
        if row is None:
            raise DomainError("ACCOUNT_EXISTS", "Не удалось создать аккаунт с этим email", 409)
        return dict(row)

    def authenticate(self, email, password):
        with closing(self.store.connect()) as db:
            row = db.execute("SELECT * FROM accounts WHERE email = ?", (email,)).fetchone()
        salt = row["password_salt"] if row else bytes(16)
        expected = row["password_hash"] if row else bytes(32)
        matches = secrets.compare_digest(_password_hash(password, salt), expected)
        if not matches or row is None:
            raise DomainError("INVALID_CREDENTIALS", "Неверный email или пароль", 401)
        return {key: row[key] for key in _PUBLIC_FIELDS}

    def open_session(self, user_id, previous_token):
        token = secrets.token_hex(32)
        now = int(time.time())
        with closing(self.store.connect()) as db, db:
            db.execute("DELETE FROM account_sessions WHERE expires_at <= ?", (now,))
            if previous_token:
                db.execute(
                    "DELETE FROM account_sessions WHERE digest = ?", (_digest(previous_token),)
                )
            db.execute(
                "INSERT INTO account_sessions VALUES (?, ?, ?)",
                (_digest(token), user_id, now + SESSION_TTL),
            )
        return token

    def user_for(self, token):
        with closing(self.store.connect()) as db:
            row = db.execute(
                """
                SELECT a.id, a.email, a.display_name, a.default_group_id, a.role
                FROM account_sessions AS s JOIN accounts AS a ON a.id = s.account_id
                WHERE s.digest = ? AND s.expires_at > ?
                """,
                (_digest(token), int(time.time())),
            ).fetchone()
        return dict(row) if row else None

    def logout(self, token):
        if token:
            with closing(self.store.connect()) as db, db:
                db.execute("DELETE FROM account_sessions WHERE digest = ?", (_digest(token),))

    def update_profile(self, user_id, name, group_id):
        with closing(self.store.connect()) as db, db:
            row = db.execute(
                """
                UPDATE accounts SET display_name = ?, default_group_id = ? WHERE id = ?
                RETURNING id, email, display_name, default_group_id, role
                """,
                (name, group_id, user_id),
            ).fetchone()
        return dict(row)
