"""Outside-service errors become messages people can act on (backend/api/upstream.py)."""

from types import SimpleNamespace

import pytest

openai = pytest.importorskip("openai")
httpx = pytest.importorskip("httpx")

import upstream  # noqa: E402

REQ = httpx.Request("POST", "https://api.openai.com/v1/responses")


def status_error(cls, code, body=None):
    return cls("boom", response=httpx.Response(code, request=REQ), body=body)


@pytest.mark.parametrize("error, status, words", [
    (status_error(openai.AuthenticationError, 401), 503, "owner"),  # 지난번 키 만료: 500이 아니라
    (status_error(openai.RateLimitError, 429, {"code": "insufficient_quota"}), 503, "budget"),
    (status_error(openai.RateLimitError, 429), 503, "busy"),
    (openai.APITimeoutError(request=REQ), 504, "too long"),
    (openai.APIConnectionError(request=REQ), 503, "cannot reach"),
    (status_error(openai.InternalServerError, 500), 503, "problems"),
    (status_error(openai.BadRequestError, 400), 502, "returned an error"),
])
def test_openai_errors_get_a_status_and_a_plain_message(error, status, words):
    got_status, message = upstream.describe(error)
    assert got_status == status and words in message
    assert "boom" not in message  # 내부 오류 문구는 사용자에게 보이지 않는다 (로그에만)


def test_other_errors_are_left_alone():
    assert upstream.describe(ValueError("bug")) is None
    assert upstream.user_message(ValueError("bug")) == "ValueError: bug"


def test_api_returns_503_instead_of_500(monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    from contextlib import closing

    from fastapi.testclient import TestClient

    import auth_api
    import main
    import store
    import uploads

    monkeypatch.setattr(store, "DB_PATH", tmp_path / "app.db")
    with closing(store.connect()) as c:
        store.add_company(c, "vlo", "Valero")
    main.STATE["deps"] = SimpleNamespace(embedder=None, milvus=None, collection="t", registry=[], pdfs={})
    uploads.WORKER.update(worker=object(), on_change=lambda: None)

    def expired(*a, **k):
        raise status_error(openai.AuthenticationError, 401)

    monkeypatch.setattr(main, "ask", expired)
    main.app.dependency_overrides[auth_api.current_user] = lambda: {"id": 1, "plan": "free", "is_admin": False}
    try:
        with TestClient(main.app) as client:
            r = client.post("/ask", json={"question": "Why did net income change?", "company_id": "vlo"})
        assert r.status_code == 503 and r.json()["detail"]["reason"] == "upstream"
    finally:
        main.app.dependency_overrides.clear()
        main.STATE.clear()
        uploads.WORKER.update(worker=None, on_change=None)


def test_startup_check_reports_without_crashing():
    class Models:
        def __init__(self, fail):
            self.fail = fail

        def retrieve(self, model):
            if self.fail:
                raise status_error(openai.AuthenticationError, 401)

    assert upstream.check_openai(SimpleNamespace(models=Models(False)), "m") == "ok"
    assert upstream.check_openai(SimpleNamespace(models=Models(True)), "m") == "error"
