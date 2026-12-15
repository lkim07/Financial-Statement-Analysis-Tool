"""Sign-up, sign-in, sign-out, current user (Phase 11-3, decision 054, docs/design/auth.md).

    POST /auth/signup   {email, password, invite_code, name?} -> session cookie
    POST /auth/login    {email, password}                     -> session cookie
    POST /auth/logout                                         -> cookie removed
    GET  /me            the signed-in user (401 if none)
    PATCH /me           {name}: display name
    POST /me/password   {current_password, new_password}: ends every session, then signs this browser in again

`current_user` is the dependency other endpoints will use (step 3). Tests replace it with
app.dependency_overrides instead of signing in for every test.
"""

import os
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "auth"))
import accounts  # noqa: E402
import quotas  # noqa: E402

COOKIE = "session"
# 운영(HTTPS)에서는 반드시 Secure. 로컬 http 개발에서 브라우저가 쿠키를 버리면 COOKIE_SECURE=0
SECURE = os.environ.get("COOKIE_SECURE", "1") != "0"
# 이 사이트 말고 쓰기 요청을 받아 줄 출처. 쉼표로 구분. 설정하지 않으면 로컬 개발 서버(Vite)만.
# 운영에서는 ALLOWED_ORIGINS=""(빈 값)로 둔다: 화면과 API가 같은 주소라 같은 사이트 검사만으로 충분하다
DEV_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000"
EXTRA_ORIGINS = {o.strip() for o in os.environ.get("ALLOWED_ORIGINS", DEV_ORIGINS).split(",") if o.strip()}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}

router = APIRouter()


def db():
    return closing(accounts.connect())


def set_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=accounts.SESSION_DAYS * 24 * 3600, httponly=True,
                        secure=SECURE, samesite="lax", path="/")


def current_user(request: Request) -> dict:
    with db() as conn:
        user = accounts.session_user(conn, request.cookies.get(COOKIE))
    if user is None:
        raise HTTPException(401, "sign in required")
    return accounts.public(user)


class SignupIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)  # argon2에 아주 긴 입력을 넣어 서버를 괴롭히지 못하게
    invite_code: str = Field(max_length=40)
    name: str | None = Field(default=None, max_length=80)


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


@router.post("/auth/signup", status_code=201)
def signup(body: SignupIn, response: Response):
    with db() as conn:
        try:
            uid = accounts.signup(conn, body.email, body.password, body.invite_code, body.name)
        except accounts.AuthError as e:
            raise HTTPException(400, str(e)) from e
        set_cookie(response, accounts.create_session(conn, uid))
        return accounts.public(accounts.get_user(conn, uid))


@router.post("/auth/login")
def login(body: LoginIn, response: Response):
    with db() as conn:
        try:
            user = accounts.authenticate(conn, body.email, body.password)
        except accounts.TooManyAttempts as e:
            raise HTTPException(429, str(e)) from e
        except accounts.AuthError as e:
            raise HTTPException(401, str(e)) from e
        set_cookie(response, accounts.create_session(conn, user["id"]))
        return accounts.public(user)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response):
    with db() as conn:
        accounts.delete_session(conn, request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/", httponly=True, secure=SECURE, samesite="lax")


@router.get("/me")
def me(user: dict = Depends(current_user)):
    with db() as conn:
        return {**user, "usage": quotas.status(conn, user)}


def check_quota(user: dict, kind: str) -> None:
    """한도에 닿았으면 429. 비용이 드는 일(LLM, LlamaParse)을 시작하기 전에 부른다."""
    with db() as conn:
        try:
            quotas.check(conn, user, kind)
        except quotas.QuotaExceeded as e:
            raise HTTPException(429, e.detail()) from e


def count_usage(user: dict, kind: str) -> None:
    """일이 끝난 뒤에 한 번 센다. 기록이 실패해도 사용자의 답은 막지 않는다."""
    try:
        with db() as conn:
            quotas.record(conn, user["id"], kind)
    except Exception as e:  # noqa: BLE001
        print(f"[quota] could not record {kind} for user {user['id']}: {e}")


class ProfileIn(BaseModel):
    name: str | None = Field(default=None, max_length=80)


@router.patch("/me")
def update_me(body: ProfileIn, user: dict = Depends(current_user)):
    with db() as conn:
        accounts.set_name(conn, user["id"], body.name)
        fresh = accounts.public(accounts.get_user(conn, user["id"]))
        return {**fresh, "usage": quotas.status(conn, fresh)}


class PasswordIn(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(max_length=200)


@router.post("/me/password")
def change_password(body: PasswordIn, response: Response, user: dict = Depends(current_user)):
    """지금 비밀번호를 다시 확인한다: 잠깐 자리를 비운 사이 남이 이 브라우저로 바꾸지 못하게.
    바꾸면 모든 세션을 끝낸다 (다른 기기에서 로그인해 둔 것까지). 이 브라우저는 새 세션으로 이어진다."""
    with db() as conn:
        try:
            accounts.authenticate(conn, user["email"], body.current_password)  # 틀리면 실패 기록, 5번이면 잠금
            accounts.set_password(conn, user["id"], body.new_password)
        except accounts.TooManyAttempts as e:
            raise HTTPException(429, str(e)) from e
        except accounts.AuthError as e:
            message = "current password is wrong" if "wrong email or password" in str(e) else str(e)
            raise HTTPException(400, message) from e
        set_cookie(response, accounts.create_session(conn, user["id"]))
        fresh = accounts.public(accounts.get_user(conn, user["id"]))
        return {**fresh, "usage": quotas.status(conn, fresh)}


class ProfileIn(BaseModel):
    name: str | None = Field(default=None, max_length=80)


@router.patch("/me")
def update_me(body: ProfileIn, user: dict = Depends(current_user)):
    with db() as conn:
        accounts.set_name(conn, user["id"], body.name)
        return accounts.public(accounts.get_user(conn, user["id"]))


class PasswordIn(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(max_length=200)


@router.post("/me/password")
def change_password(body: PasswordIn, response: Response, user: dict = Depends(current_user)):
    """지금 비밀번호를 다시 확인한다: 잠깐 자리를 비운 사이 남이 이 브라우저로 바꾸지 못하게.
    바꾸면 모든 세션을 끝낸다 (다른 기기에서 로그인해 둔 것까지). 이 브라우저는 새 세션으로 이어진다."""
    with db() as conn:
        try:
            accounts.authenticate(conn, user["email"], body.current_password)  # 틀리면 실패 기록, 5번이면 잠금
            accounts.set_password(conn, user["id"], body.new_password)
        except accounts.TooManyAttempts as e:
            raise HTTPException(429, str(e)) from e
        except accounts.AuthError as e:
            message = "current password is wrong" if "wrong email or password" in str(e) else str(e)
            raise HTTPException(400, message) from e
        set_cookie(response, accounts.create_session(conn, user["id"]))
        return accounts.public(accounts.get_user(conn, user["id"]))


async def check_origin(request: Request, call_next):
    """CSRF 막기: 쓰기 요청이 다른 사이트에서 왔으면 거절한다.

    브라우저는 다른 출처로 보내는 POST에 Origin을 붙인다. 같은 사이트(Host와 같은 주소)이거나 허용 목록에
    있어야 한다. Origin이 없는 요청(curl, 테스트, 서버끼리)은 쿠키를 훔쳐 쓰는 공격이 아니라서 통과시킨다.
    """
    origin = request.headers.get("origin")
    if request.method in UNSAFE and origin:
        same_site = urlsplit(origin).netloc == request.headers.get("host")
        if not (same_site or origin in EXTRA_ORIGINS):
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
    return await call_next(request)


def install(app: FastAPI) -> None:
    """main.py가 부른다: 라우터와 Origin 검사를 붙인다."""
    app.include_router(router)
    app.middleware("http")(check_origin)