"""Usage quotas (Phase 11-3 step 4): free 30 questions/day, 10 uploads/month; unlimited has none."""

import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("argon2")
pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "auth"))
import accounts  # noqa: E402
import auth_api  # noqa: E402
import main  # noqa: E402
import quotas  # noqa: E402
import store  # noqa: E402
import uploads  # noqa: E402
from service import Deps  # noqa: E402

T = datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "app.db")
    c = accounts.connect()
    yield c
    c.close()


def user(conn, plan="free", email="a@example.com"):
    uid = accounts.create_user(conn, email, "a long password", plan=plan)
    return accounts.public(accounts.get_user(conn, uid))


def test_windows_are_utc_day_and_month():
    assert quotas.window("question", T) == (datetime(2026, 12, 31, tzinfo=timezone.utc),
                                            datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert quotas.window("upload", T) == (datetime(2026, 12, 1, tzinfo=timezone.utc),
                                          datetime(2027, 1, 1, tzinfo=timezone.utc))  # 12월 다음은 1월


def test_free_plan_stops_at_the_limit_and_resets(conn):
    u = user(conn)
    for _ in range(30):
        quotas.check(conn, u, "question", T)
        quotas.record(conn, u["id"], "question", T)
    with pytest.raises(quotas.QuotaExceeded) as e:
        quotas.check(conn, u, "question", T)
    assert e.value.detail() == {"message": str(e.value), "kind": "question", "limit": 30, "used": 30,
                                "resets_at": "2027-01-01T00:00:00+00:00"}
    quotas.check(conn, u, "question", datetime(2027, 1, 1, 0, 1, tzinfo=timezone.utc))  # 다음 날은 다시 0
    quotas.check(conn, u, "upload", T)  # 질문과 업로드는 따로 센다


def test_unlimited_plan_is_never_limited(conn):
    u = user(conn, plan="unlimited")
    for _ in range(40):
        quotas.record(conn, u["id"], "question", T)
    quotas.check(conn, u, "question", T)
    assert quotas.status(conn, u, T)["question"] == {"used": 40, "limit": None,
                                                     "resets_at": "2027-01-01T00:00:00+00:00"}


def test_users_are_counted_separately(conn):
    a, b = user(conn), user(conn, email="b@example.com")
    for _ in range(10):
        quotas.record(conn, a["id"], "upload", T)
    with pytest.raises(quotas.QuotaExceeded):
        quotas.check(conn, a, "upload", T)
    quotas.check(conn, b, "upload", T)


@pytest.fixture
def client(conn, monkeypatch):
    with closing(store.connect()) as c:
        store.add_company(c, "vlo", "Valero")
    main.STATE["deps"] = Deps(embedder=None, milvus=None, llm=None, model="m", router_model="m",
                              collection="test", registry=[])
    uploads.WORKER.update(worker=object(), on_change=lambda: None)
    calls = {"n": 0, "fail": False}

    def fake_ask(question, deps, **kw):
        calls["n"] += 1
        if calls["fail"]:
            raise RuntimeError("OpenAI is down")
        return {"status": "answered", "sentences": [], "sources": {}}

    monkeypatch.setattr(main, "ask", fake_ask)
    u = user(conn)
    main.app.dependency_overrides[auth_api.current_user] = lambda: u
    with TestClient(main.app, raise_server_exceptions=False) as c:
        c.calls, c.user = calls, u
        yield c
    main.app.dependency_overrides.clear()
    main.STATE.clear()
    uploads.WORKER.update(worker=None, on_change=None)


def test_ask_counts_answers_and_stops_before_calling_the_llm(client, conn, monkeypatch):
    monkeypatch.setitem(quotas.KINDS, "question", {"limit": 2, "window": "day"})
    q = {"question": "Why did it change?", "company_id": "vlo"}
    client.calls["fail"] = True
    assert client.post("/ask", json=q).status_code == 500  # 서버 오류는 한도를 쓰지 않는다
    client.calls["fail"] = False
    assert client.post("/ask", json=q).status_code == 200
    assert client.post("/ask", json=q).status_code == 200
    r = client.post("/ask", json=q)
    assert r.status_code == 429 and r.json()["detail"]["used"] == 2
    assert client.calls["n"] == 3  # 한도에 닿은 질문은 LLM까지 가지 않았다
    me = client.get("/me").json()
    assert me["usage"]["question"]["used"] == 2 and me["usage"]["question"]["limit"] == 2


def test_uploads_count_new_documents_only(client, conn, monkeypatch, tmp_path):
    pytest.importorskip("pymupdf")
    import storage
    from test_uploads import FakeWorker, cover_pdf

    monkeypatch.setattr(storage, "BACKEND", storage.LocalStorage(tmp_path))
    uploads.WORKER.update(worker=FakeWorker())
    monkeypatch.setitem(quotas.KINDS, "upload", {"limit": 1, "window": "month"})
    with closing(store.connect()) as c:
        store.add_company(c, "u1-lam", "Lam Research", owner_id=client.user["id"])

    def send(data):
        return client.post("/companies/u1-lam/documents", files={"file": ("x.pdf", data, "application/pdf")})

    pdf = cover_pdf()
    assert send(pdf).status_code == 202
    assert quotas.used(conn, client.user["id"], "upload") == 1
    r = send(cover_pdf(fy_line="For the fiscal year ended June 30, 2024"))
    assert r.status_code == 429 and r.json()["detail"]["kind"] == "upload"
    assert uploads.WORKER["worker"].jobs == ["u1-lam-10k-fy2025"]  # 두 번째는 처리되지 않았다
