"""Accounts and sign-in (Phase 11-3 step 1, docs/design/auth.md)."""

import sys
from pathlib import Path

import pytest

pytest.importorskip("argon2")
pytest.importorskip("fastapi")
from fastapi import Depends, FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "auth"), str(ROOT / "backend" / "api"), str(ROOT / "backend" / "ingest")]
import accounts  # noqa: E402
import auth_api  # noqa: E402
import store  # noqa: E402

PW = "correct horse battery"


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "app.db")
    c = accounts.connect()
    yield c
    c.close()


@pytest.fixture
def client(conn):
    app = FastAPI()
    auth_api.install(app)

    @app.post("/private")  # 로그인이 필요한 엔드포인트 하나 (3단계에서 실제 엔드포인트들에 건다)
    def private(user: dict = Depends(auth_api.current_user)):
        return {"hello": user["email"]}

    # https: 쿠키가 Secure라서 http로는 테스트 클라이언트가 쿠키를 돌려보내지 않는다
    with TestClient(app, base_url="https://testserver") as c:
        yield c


# --- 비밀번호 -----------------------------------------------------------------------------------

def test_password_is_stored_as_argon2_not_plain(conn):
    uid = accounts.create_user(conn, "A@Example.com ", PW)
    row = conn.execute("SELECT * FROM identities WHERE user_id = ?", (uid,)).fetchone()
    assert row["subject"] == "a@example.com"  # 소문자, 공백 없음
    assert row["secret_hash"].startswith("$argon2id$") and PW not in row["secret_hash"]
    # 같은 비밀번호라도 해시가 다르다 (salt)
    other = accounts.create_user(conn, "b@example.com", PW)
    assert conn.execute("SELECT secret_hash FROM identities WHERE user_id = ?", (other,)).fetchone()[0] != row["secret_hash"]


def test_short_password_and_bad_email_are_refused(conn):
    with pytest.raises(accounts.AuthError, match="at least"):
        accounts.create_user(conn, "a@example.com", "short")
    with pytest.raises(accounts.AuthError, match="valid email"):
        accounts.create_user(conn, "not-an-email", PW)


# --- 초대 코드 --------------------------------------------------------------------------------------

def test_signup_needs_a_valid_unused_invite(conn):
    code = accounts.create_invite(conn, note="test")
    with pytest.raises(accounts.AuthError, match="invite"):
        accounts.signup(conn, "a@example.com", PW, "WRONG-CODE-0000")
    assert accounts.find_user(conn, "a@example.com") is None  # 실패한 가입은 사용자를 남기지 않는다
    uid = accounts.signup(conn, "a@example.com", PW, code.lower().replace("-", ""))  # 소문자, 붙임표 없이도
    with pytest.raises(accounts.AuthError, match="invite"):
        accounts.signup(conn, "b@example.com", PW, code)  # 한 번만 쓸 수 있다
    assert conn.execute("SELECT used_by FROM invites").fetchone()[0] == uid


def test_duplicate_email_does_not_use_up_the_invite(conn):
    accounts.create_user(conn, "a@example.com", PW)
    code = accounts.create_invite(conn)
    with pytest.raises(accounts.AuthError, match="already exists"):
        accounts.signup(conn, "a@example.com", PW, code)
    assert conn.execute("SELECT used_by FROM invites").fetchone()[0] is None  # 롤백: 코드는 아직 쓸 수 있다


def test_expired_invite_is_refused(conn):
    code = accounts.create_invite(conn, days=-1)
    with pytest.raises(accounts.AuthError, match="invite"):
        accounts.signup(conn, "a@example.com", PW, code)


# --- 로그인, 세션 -----------------------------------------------------------------------------------

def test_login_throttles_after_five_failures(conn):
    accounts.create_user(conn, "a@example.com", PW)
    for _ in range(accounts.MAX_FAILURES):
        with pytest.raises(accounts.AuthError, match="wrong email or password"):
            accounts.authenticate(conn, "a@example.com", "wrong password!")
    with pytest.raises(accounts.TooManyAttempts):
        accounts.authenticate(conn, "a@example.com", PW)  # 맞는 비밀번호도 잠시 막힌다
    accounts.unlock(conn, "A@example.com")  # 관리자가 풀면 바로 들어올 수 있다
    assert accounts.authenticate(conn, "a@example.com", PW)["email"] == "a@example.com"


def test_unknown_email_and_wrong_password_look_the_same(conn):
    accounts.create_user(conn, "a@example.com", PW)
    with pytest.raises(accounts.AuthError) as unknown:
        accounts.authenticate(conn, "nobody@example.com", PW)
    with pytest.raises(accounts.AuthError) as wrong:
        accounts.authenticate(conn, "a@example.com", "wrong password!")
    assert str(unknown.value) == str(wrong.value)


def test_sessions_store_only_a_hash_and_end_on_reset_and_disable(conn):
    uid = accounts.create_user(conn, "a@example.com", PW)
    token = accounts.create_session(conn, uid)
    assert conn.execute("SELECT token_hash FROM sessions").fetchone()[0] != token
    assert accounts.session_user(conn, token)["id"] == uid
    accounts.set_password(conn, uid, "a brand new password")
    assert accounts.session_user(conn, token) is None  # 비밀번호를 바꾸면 세션이 끝난다
    token = accounts.create_session(conn, uid)
    accounts.disable(conn, uid)
    assert accounts.session_user(conn, token) is None
    with pytest.raises(accounts.AuthError):
        accounts.authenticate(conn, "a@example.com", "a brand new password")  # 비활성 사용자는 못 들어온다


# --- API ----------------------------------------------------------------------------------------

def test_signup_login_me_logout(client, conn):
    code = accounts.create_invite(conn)
    r = client.post("/auth/signup", json={"email": "a@example.com", "password": PW, "invite_code": code})
    assert r.status_code == 201 and r.json()["plan"] == "free" and "secret_hash" not in r.text
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert client.get("/me").json()["email"] == "a@example.com"
    assert client.post("/auth/logout").status_code == 204
    assert client.get("/me").status_code == 401
    assert client.post("/auth/login", json={"email": "a@example.com", "password": "nope nope nope"}).status_code == 401
    assert client.post("/auth/login", json={"email": "A@example.com", "password": PW}).status_code == 200
    assert client.post("/private").json() == {"hello": "a@example.com"}


def test_protected_endpoint_without_session_is_401(client):
    assert client.post("/private").status_code == 401


def test_cross_site_writes_are_refused(client, conn):
    accounts.create_user(conn, "a@example.com", PW)
    evil = {"origin": "https://evil.example"}
    assert client.post("/auth/login", json={"email": "a@example.com", "password": PW}, headers=evil).status_code == 403
    same = {"origin": "https://testserver"}
    assert client.post("/auth/login", json={"email": "a@example.com", "password": PW}, headers=same).status_code == 200


def test_dependency_override_skips_sign_in(client):
    """다른 테스트들이 쓸 방법: 로그인 대신 current_user를 가짜 사용자로 바꿔 끼운다."""
    client.app.dependency_overrides[auth_api.current_user] = lambda: {"id": 1, "email": "test@example.com",
                                                                      "name": None, "plan": "free", "is_admin": False}
    try:
        assert client.post("/private").json() == {"hello": "test@example.com"}
    finally:
        client.app.dependency_overrides.clear()

def test_adopt_answers_gives_old_history_to_one_user(conn):
    """로그인을 붙이기 전의 답변 기록(user_id 없음)을 관리자에게 (Phase 11-3)."""
    uid = accounts.create_user(conn, "admin@example.com", PW, is_admin=True)
    store.add_company(conn, "vlo", "Valero")
    old = store.add_answer(conn, "ask", ["vlo"], "before sign-in", {"status": "answered"})
    new = store.add_answer(conn, "ask", ["vlo"], "someone else", {"status": "answered"}, user_id=uid + 1)
    assert accounts.adopt_answers(conn, uid) == 1
    assert [a["id"] for a in store.list_answers(conn, "ask", user_id=uid)] == [old]
    assert accounts.adopt_answers(conn, uid) == 0  # 두 번 돌려도 같다
    assert store.get_answer(conn, new, user_id=uid) is None  # 남의 기록은 건드리지 않는다


def test_name_and_password_changes(client, conn):
    accounts.create_user(conn, "a@example.com", PW)
    client.post("/auth/login", json={"email": "a@example.com", "password": PW})
    assert client.patch("/me", json={"name": " Demo "}).json()["name"] == "Demo"
    assert client.patch("/me", json={"name": ""}).json()["name"] is None  # 비우면 이메일을 보여 준다
    bad = client.post("/me/password", json={"current_password": "not my password", "new_password": "x" * 12})
    assert bad.status_code == 400 and "current password" in bad.json()["detail"]
    short = client.post("/me/password", json={"current_password": PW, "new_password": "short"})
    assert short.status_code == 400 and "at least" in short.json()["detail"]
    other = accounts.create_session(conn, accounts.find_user(conn, "a@example.com")["id"])  # 다른 기기
    ok = client.post("/me/password", json={"current_password": PW, "new_password": "a new long password"})
    assert ok.status_code == 200
    assert client.get("/me").status_code == 200  # 이 브라우저는 새 세션으로 이어진다
    assert accounts.session_user(conn, other) is None  # 다른 기기의 세션은 끝났다
    assert accounts.authenticate(conn, "a@example.com", "a new long password")
