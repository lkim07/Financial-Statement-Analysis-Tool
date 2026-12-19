"""Accounts, passwords, sessions, invites (Phase 11-3, decision 054, docs/design/auth.md).

Pure functions over the app database (data/app.db): no FastAPI here, so they are easy to test and the
admin CLI uses the same code as the API.

Passwords: argon2id (slow, memory-hard, salted): a leaked database cannot be brute-forced cheaply.
Session tokens and invite codes: random, so a fast SHA-256 is enough. Only hashes are stored: someone
who reads the database cannot sign in with what they find there.
"""

import hashlib
import re
import secrets
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
import store  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    email       TEXT NOT NULL UNIQUE,            -- 소문자로 저장한다
    name        TEXT,
    plan        TEXT NOT NULL DEFAULT 'free',    -- 'free' | 'unlimited'
    is_admin    INTEGER NOT NULL DEFAULT 0,
    invited_by  INTEGER REFERENCES users(id),
    disabled_at TEXT,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identities (          -- 사용자 한 명, 로그인 방법 여러 개 (decision 051)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    provider    TEXT NOT NULL,                   -- 'password' (지금), 'google', 'github' (나중에)
    subject     TEXT NOT NULL,                   -- password: 이메일. OAuth: 그 서비스의 사용자 id
    secret_hash TEXT,                            -- password: argon2 해시. OAuth: NULL
    created_at  TEXT NOT NULL,
    UNIQUE (provider, subject)
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash   TEXT PRIMARY KEY,               -- 토큰 자체는 저장하지 않는다
    user_id      INTEGER NOT NULL REFERENCES users(id),
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    code_hash  TEXT PRIMARY KEY,
    created_by INTEGER REFERENCES users(id),
    note       TEXT,
    expires_at TEXT NOT NULL,
    used_by    INTEGER REFERENCES users(id),
    used_at    TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS login_failures (
    email      TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS login_failures_email ON login_failures (email, created_at);
CREATE TABLE IF NOT EXISTS usage_events (        -- 사용량 한도 (quotas.py): 질문, 업로드 한 번에 한 줄
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    kind       TEXT NOT NULL,                    -- 'question' | 'upload'
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_events_user ON usage_events (user_id, kind, created_at);
"""

MIN_PASSWORD = 10
SESSION_DAYS = 30
INVITE_DAYS = 14
MAX_FAILURES, FAILURE_WINDOW = 5, timedelta(minutes=15)
PLANS = ("free", "unlimited")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# 헷갈리는 글자(0/O, 1/I/L)를 뺀 초대 코드 글자: 사람이 받아 적는다
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

_hasher = PasswordHasher()  # argon2id, 라이브러리 기본 비용 (OWASP 권장 범위)
# 없는 이메일로 로그인해도 비밀번호 검사만큼 시간이 걸리게: 응답 시간으로 가입 여부를 알아내지 못하게
_DUMMY_HASH = _hasher.hash("not-a-real-password")


class AuthError(Exception):
    """사용자에게 보여 줄 수 있는 이유를 담는다 (API가 4xx로 바꾼다)."""


class TooManyAttempts(AuthError):
    pass


# --- 시간 -------------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(t: datetime) -> str:
    return t.isoformat()  # store.now()와 같은 모양: 문자열 비교가 시간 비교가 된다


# --- 연결과 기본 ---------------------------------------------------------------------------------

def connect(path=None) -> sqlite3.Connection:
    conn = store.connect(path)
    conn.executescript(SCHEMA)
    return conn


def normalize_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL.match(email):
        raise AuthError("enter a valid email address")
    return email


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"password must be at least {MIN_PASSWORD} characters")
    return _hasher.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def public(user: sqlite3.Row | dict) -> dict:
    """API로 내보내는 사용자 정보 (해시는 절대 포함하지 않는다)."""
    u = dict(user)
    return {"id": u["id"], "email": u["email"], "name": u["name"], "plan": u["plan"],
            "is_admin": bool(u["is_admin"])}


def get_user(conn: sqlite3.Connection, user_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def find_user(conn: sqlite3.Connection, email: str) -> dict | None:
    row = conn.execute("SELECT * FROM users WHERE email = ?", (normalize_email(email),)).fetchone()
    return dict(row) if row else None


def _insert_user(conn, email: str, password: str, name=None, invited_by=None, is_admin=False,
                 plan="free") -> int:
    """트랜잭션은 부르는 쪽이 연다 (가입: 초대 코드 사용과 한 묶음)."""
    if plan not in PLANS:
        raise AuthError(f"unknown plan '{plan}'")
    secret = hash_password(password)
    t = _iso(_now())
    try:
        cur = conn.execute("INSERT INTO users (email, name, plan, is_admin, invited_by, created_at)"
                           " VALUES (?, ?, ?, ?, ?, ?)", (email, name, plan, int(is_admin), invited_by, t))
    except sqlite3.IntegrityError as e:
        raise AuthError("an account with this email already exists") from e
    conn.execute("INSERT INTO identities (user_id, provider, subject, secret_hash, created_at)"
                 " VALUES (?, 'password', ?, ?, ?)", (cur.lastrowid, email, secret, t))
    return cur.lastrowid


def create_user(conn, email: str, password: str, **kwargs) -> int:
    """관리자 명령어용 (초대 코드 없이)."""
    email = normalize_email(email)
    with conn:
        return _insert_user(conn, email, password, **kwargs)


# --- 초대 코드와 가입 ------------------------------------------------------------------------------

def normalize_code(code: str) -> str:
    """'gkuh rrr4-r4ma', 'GKUHRRR4R4MA' -> 'GKUH-RRR4-R4MA'. 대소문자, 띄어쓰기, 붙임표는 사람마다 다르게 적는다."""
    plain = re.sub(r"[^A-Z0-9]", "", (code or "").upper())
    return "-".join(plain[i:i + 4] for i in range(0, len(plain), 4))


def create_invite(conn, created_by: int | None = None, note: str | None = None, days: int = INVITE_DAYS) -> str:
    """코드는 한 번만 보여 준다. DB에는 해시만 남는다."""
    code = "-".join("".join(secrets.choice(CODE_ALPHABET) for _ in range(4)) for _ in range(3))
    t = _now()
    with conn:
        conn.execute("INSERT INTO invites (code_hash, created_by, note, expires_at, created_at) VALUES (?, ?, ?, ?, ?)",
                     (_sha256(code), created_by, note, _iso(t + timedelta(days=days)), _iso(t)))
    return code


def signup(conn, email: str, password: str, invite_code: str, name: str | None = None) -> int:
    """초대 코드 사용과 사용자 만들기를 한 트랜잭션으로: 둘 중 하나가 실패하면 둘 다 없던 일이 된다.

    코드는 조건부 UPDATE 한 번으로 '쓰지 않았고 만료되지 않았으면 사용'한다: 두 사람이 같은 코드로
    동시에 가입해도 한 명만 성공한다 (확인 따로, 쓰기 따로면 둘 다 통과한다).
    """
    email = normalize_email(email)
    code_hash = _sha256(normalize_code(invite_code))
    now = _iso(_now())
    with conn:
        row = conn.execute("SELECT created_by FROM invites WHERE code_hash = ?", (code_hash,)).fetchone()
        user_id = _insert_user(conn, email, password, name=name, invited_by=row["created_by"] if row else None)
        cur = conn.execute("UPDATE invites SET used_by = ?, used_at = ? WHERE code_hash = ?"
                           " AND used_by IS NULL AND expires_at > ?", (user_id, now, code_hash, now))
        if cur.rowcount != 1:
            raise AuthError("this invite code is not valid (unknown, already used or expired)")  # 롤백된다
    return user_id


# --- 로그인 ---------------------------------------------------------------------------------------

def authenticate(conn, email: str, password: str) -> dict:
    """맞으면 사용자, 틀리면 AuthError. 같은 이메일로 15분에 5번 틀리면 TooManyAttempts."""
    email = normalize_email(email)
    since = _iso(_now() - FAILURE_WINDOW)
    failures = conn.execute("SELECT COUNT(*) FROM login_failures WHERE email = ? AND created_at > ?",
                            (email, since)).fetchone()[0]
    if failures >= MAX_FAILURES:
        raise TooManyAttempts("too many failed sign-ins; try again in 15 minutes")
    row = conn.execute("SELECT u.*, i.secret_hash FROM users u JOIN identities i ON i.user_id = u.id"
                       " WHERE i.provider = 'password' AND i.subject = ?", (email,)).fetchone()
    ok = verify_password(row["secret_hash"] if row else _DUMMY_HASH, password)
    if not (row and ok) or row["disabled_at"]:
        with conn:
            conn.execute("INSERT INTO login_failures (email, created_at) VALUES (?, ?)", (email, _iso(_now())))
        # 이메일이 없는지, 비밀번호가 틀렸는지 구분하지 않는다: 가입 여부를 알려 주지 않는다
        raise AuthError("wrong email or password")
    with conn:
        conn.execute("DELETE FROM login_failures WHERE email = ?", (email,))
        if _hasher.check_needs_rehash(row["secret_hash"]):  # 해시 비용을 올리면 다음 로그인 때 새 비용으로
            conn.execute("UPDATE identities SET secret_hash = ? WHERE provider = 'password' AND subject = ?",
                         (_hasher.hash(password), email))
    return get_user(conn, row["id"])


# --- 세션 -----------------------------------------------------------------------------------------

def create_session(conn, user_id: int) -> str:
    token = secrets.token_urlsafe(32)  # 256비트
    t = _now()
    with conn:
        conn.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at, last_seen_at)"
                     " VALUES (?, ?, ?, ?, ?)",
                     (_sha256(token), user_id, _iso(t), _iso(t + timedelta(days=SESSION_DAYS)), _iso(t)))
    return token


def session_user(conn, token: str | None) -> dict | None:
    """쿠키의 토큰 -> 사용자. 만료, 비활성 사용자면 None. 쓰는 동안 만료를 늦춘다 (하루에 한 번만 기록)."""
    if not token:
        return None
    t = _now()
    row = conn.execute("SELECT s.token_hash, s.expires_at, s.last_seen_at, u.* FROM sessions s"
                       " JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?", (_sha256(token),)).fetchone()
    if row is None or row["expires_at"] <= _iso(t) or row["disabled_at"]:
        return None
    if row["last_seen_at"] < _iso(t - timedelta(days=1)):
        with conn:
            conn.execute("UPDATE sessions SET last_seen_at = ?, expires_at = ? WHERE token_hash = ?",
                         (_iso(t), _iso(t + timedelta(days=SESSION_DAYS)), row["token_hash"]))
    return get_user(conn, row["id"])


def delete_session(conn, token: str | None) -> None:
    if token:
        with conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_sha256(token),))


def end_sessions(conn, user_id: int) -> int:
    with conn:
        return conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,)).rowcount


# --- 관리자 ---------------------------------------------------------------------------------------

def set_password(conn, user_id: int, password: str) -> None:
    """비밀번호를 바꾸고 모든 세션을 끝낸다 (도난당한 세션이 있었다면 같이 끝난다)."""
    secret = hash_password(password)
    with conn:
        conn.execute("UPDATE identities SET secret_hash = ? WHERE user_id = ? AND provider = 'password'",
                     (secret, user_id))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


def set_name(conn, user_id: int, name: str | None) -> None:
    """표시 이름 (화면 오른쪽 위). 빈 값이면 이메일을 보여 준다."""
    name = (name or "").strip() or None
    if name and len(name) > 80:
        raise AuthError("name is too long (80 characters at most)")
    with conn:
        conn.execute("UPDATE users SET name = ? WHERE id = ?", (name, user_id))


def set_plan(conn, user_id: int, plan: str) -> None:
    if plan not in PLANS:
        raise AuthError(f"unknown plan '{plan}' (allowed: {', '.join(PLANS)})")
    with conn:
        conn.execute("UPDATE users SET plan = ? WHERE id = ?", (plan, user_id))


def disable(conn, user_id: int) -> None:
    with conn:
        conn.execute("UPDATE users SET disabled_at = ? WHERE id = ?", (_iso(_now()), user_id))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


def unlock(conn, email: str) -> int:
    """로그인 실패 기록을 지운다 (관리자: 본인 확인을 마친 사용자가 15분을 기다리지 않게)."""
    with conn:
        return conn.execute("DELETE FROM login_failures WHERE email = ?", (normalize_email(email),)).rowcount


def adopt_answers(conn, user_id: int) -> int:
    """주인 없는 답변 기록(로그인을 붙이기 전의 기록)을 이 사용자의 것으로 (Phase 11-3, 결정: 관리자 소유)."""
    with conn:
        return conn.execute("UPDATE answers SET user_id = ? WHERE user_id IS NULL", (user_id,)).rowcount


def temporary_password() -> str:
    return secrets.token_urlsafe(12)  # 16글자