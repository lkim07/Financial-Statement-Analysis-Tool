"""답변 기록 (Phase 10-7): 저장, 목록, '문서가 바뀐 뒤의 옛 답' 표시, 폴더를 지우면 같이 지우기."""


import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import auth_api  # noqa: E402
import history  # noqa: E402
import store  # noqa: E402

ANSWER = {"question": "Why?", "status": "answered", "sentences": [{"text": "x", "citations": ["vlo:c1"]}],
          "sources": {"vlo:c1": {"page": 77, "highlights": [{"page": 77, "bbox": [1, 2, 3, 4], "level": "exact"}]}}}


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "app.db")
    c = store.connect()
    for cid, name in [("vlo", "Valero"), ("lrcx", "Lam")]:
        store.add_company(c, cid, name)
    store.add_document(c, {"doc_id": "vlo-10k-fy2025", "company_id": "vlo", "doc_type": "10-K", "fiscal_year": 2025,
                           "file": "a.pdf", "sha256": "a" * 64}, status="ready")
    store.add_document(c, {"doc_id": "lrcx-10k-fy2025", "company_id": "lrcx", "doc_type": "10-K",
                           "fiscal_year": 2025, "file": "b.pdf", "sha256": "b" * 64}, status="ready")
    yield c
    c.close()


def test_saved_answer_comes_back_exactly(conn):
    aid = store.add_answer(conn, "ask", ["vlo"], "Why?", ANSWER)
    got = store.get_answer(conn, aid)
    assert got["response"] == ANSWER  # 하이라이트 좌표까지 그대로: 다시 계산하지 않는다
    assert got["stale"] is False and got["company_ids"] == ["vlo"]


def test_new_document_makes_old_answers_stale(conn):
    aid = store.add_answer(conn, "ask", ["vlo"], "Why?", ANSWER)
    lam = store.add_answer(conn, "ask", ["lrcx"], "Why?", ANSWER)
    store.add_document(conn, {"doc_id": "vlo-10q-2026-09-30", "company_id": "vlo", "doc_type": "10-Q",
                              "fiscal_year": 2026, "file": "c.pdf", "sha256": "c" * 64}, status="ready")
    assert store.get_answer(conn, aid)["stale"] is True
    assert store.get_answer(conn, lam)["stale"] is False  # 다른 회사의 답은 그대로


def test_renaming_does_not_make_answers_stale(conn):
    aid = store.add_answer(conn, "ask", ["vlo"], "Why?", ANSWER)
    store.rename_document(conn, "vlo-10k-fy2025", "Annual report")
    assert store.get_answer(conn, aid)["stale"] is False


def test_reprocessing_makes_answers_stale(conn, monkeypatch):
    aid = store.add_answer(conn, "ask", ["vlo"], "Why?", ANSWER)
    monkeypatch.setattr(store, "now", lambda: "2099-01-01T00:00:00+00:00")
    store.set_status(conn, "vlo-10k-fy2025", "ready")  # 다시 처리가 끝났다: 숫자가 바뀌었을 수 있다
    assert store.get_answer(conn, aid)["stale"] is True


def test_lists_are_per_folder_and_newest_first(conn):
    a = store.add_answer(conn, "ask", ["vlo"], "first", ANSWER)
    b = store.add_answer(conn, "ask", ["vlo"], "second", ANSWER)
    store.add_answer(conn, "ask", ["lrcx"], "lam", ANSWER)
    c = store.add_answer(conn, "compare", ["vlo", "lrcx"], "compare", ANSWER)
    assert [x["id"] for x in store.list_answers(conn, "ask", "vlo")] == [b, a]
    assert "response" not in store.list_answers(conn, "ask", "vlo")[0]  # 목록은 가볍게
    assert [x["id"] for x in store.list_answers(conn, "compare")] == [c]


def test_deleting_a_folder_deletes_its_answers(conn):
    store.add_answer(conn, "ask", ["lrcx"], "lam", ANSWER)
    store.add_answer(conn, "compare", ["vlo", "lrcx"], "compare", ANSWER)
    keep = store.add_answer(conn, "ask", ["vlo"], "valero", ANSWER)
    store.delete_document(conn, "lrcx-10k-fy2025")
    store.delete_company(conn, "lrcx")
    left = conn.execute("SELECT id FROM answers").fetchall()
    assert [r["id"] for r in left] == [keep]  # Lam이 들어간 비교 답도 지웠다


def test_api(conn):
    app = FastAPI()
    app.include_router(history.router)
    app.dependency_overrides[auth_api.current_user] = lambda: {"id": 1, "is_admin": False}
    client = TestClient(app)
    aid = history.save("ask", ["vlo"], "Why?", ANSWER, user_id=1)
    assert client.get("/answers", params={"kind": "ask", "company_id": "vlo"}).json()[0]["id"] == aid
    assert client.get(f"/answers/{aid}").json()["response"] == ANSWER
    assert client.get("/answers/999").status_code == 404
    assert client.get("/answers", params={"kind": "other"}).status_code == 422


def test_save_failure_does_not_break_the_answer(monkeypatch):
    def broken():
        raise OSError("disk full")
    monkeypatch.setattr(store, "connect", broken)
    assert history.save("ask", ["vlo"], "Why?", ANSWER) is None

def test_answers_belong_to_the_user_who_asked(conn):
    """다른 사용자의 질문 기록은 목록에도 없고, id로 열어도 없는 것과 같다 (Phase 11-3)."""
    app = FastAPI()
    app.include_router(history.router)
    mine = history.save("ask", ["vlo"], "mine", ANSWER, user_id=1)
    theirs = history.save("ask", ["vlo"], "theirs", ANSWER, user_id=2)
    app.dependency_overrides[auth_api.current_user] = lambda: {"id": 1, "is_admin": False}
    client = TestClient(app)
    assert [a["id"] for a in client.get("/answers", params={"kind": "ask", "company_id": "vlo"}).json()] == [mine]
    assert client.get(f"/answers/{theirs}").status_code == 404
    app.dependency_overrides.clear()
    assert client.get("/answers", params={"kind": "ask"}).status_code == 401  # 로그인하지 않으면 아무것도


def test_users_delete_their_own_history(conn):
    app = FastAPI()
    app.include_router(history.router)
    app.dependency_overrides[auth_api.current_user] = lambda: {"id": 1, "is_admin": False}
    client = TestClient(app)
    a = history.save("ask", ["vlo"], "one", ANSWER, user_id=1)
    b = history.save("ask", ["vlo"], "two", ANSWER, user_id=1)
    history.save("ask", ["lrcx"], "lam", ANSWER, user_id=1)
    history.save("compare", ["vlo", "lrcx"], "both", ANSWER, user_id=1)
    theirs = history.save("ask", ["vlo"], "theirs", ANSWER, user_id=2)
    assert client.delete(f"/answers/{a}").status_code == 204
    assert client.delete(f"/answers/{theirs}").status_code == 404  # 남의 기록은 지울 수 없다 (없는 것과 같다)
    assert client.delete("/answers", params={"kind": "ask", "company_id": "vlo"}).json() == {"deleted": 1}  # b만
    left = {(r["kind"], r["question"]) for r in conn.execute("SELECT kind, question FROM answers")}
    assert left == {("ask", "lam"), ("compare", "both"), ("ask", "theirs")}  # 다른 폴더, 비교, 남의 것은 그대로
    assert b not in [r["id"] for r in conn.execute("SELECT id FROM answers")]
